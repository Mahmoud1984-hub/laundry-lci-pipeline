#!/usr/bin/env python3
"""
clax_pipeline.py - Clax DF1 "Cycle Records Report" -> reconciled laundry inventory (CSV)

Steps
  1. Parse cycle records for each washer (PDF via `pdftotext -layout`, or a text export).
  2. Reconcile record-level chemical totals against the "Chemical" report.
  3. Detect split Cold Washing cycles (two consecutive records that together form one cycle),
     merge them (doses are summed, nothing is deleted) and flag them.
  4. Write CSV tables ready for an openLCA inventory plus a QA report.

Only the Python standard library is used (pdftotext from poppler is needed for PDF input).

Example
  python3 clax_pipeline.py \
      --washer 1=w1.pdf:26 --washer 2=w2.txt:45 --washer 3=w3.pdf:45 \
      --chemical Chemical.pdf --year 2025 --out results --gap-max 3 --mode strict

Everything marked ASSUMPTION below is an input you should confirm or replace.
"""
import argparse
import csv
import json
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

# --------------------------------------------------------------------------- constants
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}

# Dose column order printed in the report header (verified against the per-washer totals).
CHEMICALS = ["Neutrapur", "Soft Extra", "Alfa", "Sonril", "Color", "Hypo", "Build Lite", "Sept"]

# Report names -> short names (for the Chemical report)
CHEM_REPORT_NAMES = {
    "Clax Neutrapur": "Neutrapur", "Clax Soft Extra": "Soft Extra", "Clax Alfa": "Alfa",
    "Clax Sonril Ultr": "Sonril", "Clax 200 Color": "Color", "Clax Hypo": "Hypo",
    "Clax Build Lite": "Build Lite", "Clax Sept": "Sept",
}

# ASSUMPTION: classification -> programme number (confirmed by the 01 xx NN codes in the report header)
PROGRAMME = {"Heavy Sheets CL": 1, "Meduim Sheet CL": 2, "Uniforms": 3, "Heavy Sheets Oxy": 4,
             "Meduim Sheets Ox": 5, "Sour Bath": 6, "Heavy Sheets": 10, "Meduim Sheets": 11,
             "Cold Washing": 13}

# Style B (raw text export): number order is  Hypo, runtime, weight, y1..y7, excess, turnaround.
# ASSUMPTION: y1=Neutrapur, y5=Alfa could not be verified independently (see reconciliation table).
STYLE_B_MAP = {"x": "Hypo", "y1": "Neutrapur", "y2": "Soft Extra", "y3": "Build Lite",
               "y4": "Sept", "y5": "Alfa", "y6": "Sonril", "y7": "Color"}

# Split-cycle patterns (mL) for the 45 kg machines.  Part A = wash, part B = softener/sour.
# ASSUMPTION: edit if your dosing set-points differ.  Keys are short chemical names.
PATTERNS = {
    45: {"A": {"Sonril": 80, "Color": 80, "Build Lite": 160},
         "B": {"Soft Extra": 100, "Sept": 50}},
}

# ASSUMPTION: load factor (actual kg / nominal kg) by programme; range for bulky items.
# Source: operating-decision table (sheets/uniforms 36 of 45 kg = 0.80; duvets, blankets, pillows 0.33-0.62).
LOAD_FACTORS = {1: (0.80, 0.80), 3: (0.80, 0.80), 10: (0.80, 0.80), 2: (0.80, 0.80), 13: (0.35, 0.62)}

ERROR_RUNTIME_MIN = 300        # records with run time above this are flagged as suspected error cycles

ROW_A = re.compile(  # layout export: date time dispenser class washer runtime weight 8 doses excess turnaround
    r"^\s*(\d\d-[A-Za-z]{3})\s*(\d\d:\d\d)\s+(\d+)\s+(.+?)\s+(\d)\s+([\d,]+)\s+(\d+)\s+"
    r"((?:-?\d+\s+){7}-?\d+)\s+(-?\d+)\s+(\d+)\s*$")
ROW_B = re.compile(  # raw export: date time washer dispenser class + 12 numbers
    r"^\s*(\d\d-[A-Za-z]{3})\s*(\d\d:\d\d)\s+(\d+)\s+(\d+)\s+(.+?)\s+((?:-?[\d,]+\s+){11}-?[\d,]+)\s*$")
CYCLE_TOTAL_A = re.compile(r"Cycle Totals:\s+(\d+)\s+cycles")
CYCLE_TOTAL_B = re.compile(r"^\s*(\d+)\s+cycles\s+[\d.]+\s*$")
CHEM_LINE = re.compile(
    r"^\s*(Clax [A-Za-z0-9 ]+?)\s+[\d.]+\s*\$[\d.,]+\s+[\d.]+\s*\$[\d.,]+\s+[\d.]+\s*\$[\d.,]+\s+"
    r"([\d.]+)\s*\$([\d.,]+)\s*$")


# --------------------------------------------------------------------------- reading
def read_text(path):
    p = Path(path)
    if p.suffix.lower() == ".pdf":
        return subprocess.run(["pdftotext", "-layout", str(p), "-"], check=True,
                              capture_output=True, text=True).stdout
    return p.read_text(encoding="utf-8", errors="replace")


def parse_washer(path, washer, capacity, year):
    text = read_text(path)
    records, unmatched = [], 0
    for line in text.splitlines():
        if not re.match(r"^\s*\d\d-[A-Za-z]{3}\s*\d\d:\d\d", line):
            continue
        m = ROW_A.match(line)
        if m:
            d, t, _disp, cls, _w, rt, wt, doses, ex, ta = m.groups()
            dose_list = [int(x) for x in doses.split()]
            rt, wt, ex, ta = int(rt.replace(",", "")), int(wt), int(ex), int(ta)
        else:
            m = ROW_B.match(line)
            if not m:
                unmatched += 1
                continue
            d, t, _w, _disp, cls, nums = m.groups()
            n = [int(x.replace(",", "")) for x in nums.split()]
            # The raw text export prints the 'x' dose (Hypo) first in most rows (layout L1) but last in others (L2).
            # The weight token equals the machine capacity, which tells the two layouts apart.
            if n[2] == capacity:                      # L1: x, run, weight, y1..y7, excess, turnaround
                x, rt, wt, y, ex, ta = n[0], n[1], n[2], n[3:10], n[10], n[11]
            elif n[1] == capacity:                    # L2: run, weight, y1..y7, x, excess, turnaround
                rt, wt, y, x, ex, ta = n[0], n[1], n[2:9], n[9], n[10], n[11]
            else:
                unmatched += 1
                continue
            pos = {"x": x, **{f"y{i + 1}": y[i] for i in range(7)}}
            inv = {v: k for k, v in STYLE_B_MAP.items()}
            dose_list = [pos[inv[c]] for c in CHEMICALS]
        day, mon = d.split("-")
        hh, mi = t.split(":")
        start = datetime(year, MONTHS[mon], int(day), int(hh), int(mi))
        records.append({
            "washer": washer, "capacity_kg": capacity, "start": start, "classification": cls.strip(),
            "programme": PROGRAMME.get(cls.strip(), ""), "run_min": rt, "nominal_kg": wt,
            "excess_min": ex, "turnaround_min": ta,
            **{f"ml_{c}": v for c, v in zip(CHEMICALS, dose_list)},
        })
    declared = [int(x) for x in CYCLE_TOTAL_A.findall(text)]
    if not declared:
        declared = [int(m.group(1)) for line in text.splitlines() if (m := CYCLE_TOTAL_B.match(line))]
    return records, sum(declared), unmatched


def parse_chemical_report(path):
    totals = defaultdict(lambda: [0.0, 0.0])
    for line in read_text(path).splitlines():
        m = CHEM_LINE.match(line)
        if m and m.group(1).strip() in CHEM_REPORT_NAMES:
            name = CHEM_REPORT_NAMES[m.group(1).strip()]
            totals[name][0] += float(m.group(2))
            totals[name][1] += float(m.group(3).replace(",", ""))
    return {k: {"litres": v[0], "cost": v[1]} for k, v in totals.items()}


# --------------------------------------------------------------------------- pair detection
def matches(rec, pattern, mode):
    if rec["classification"] != "Cold Washing":
        return False
    doses = {c: rec[f"ml_{c}"] for c in CHEMICALS}
    if mode == "strict":
        want = {c: pattern.get(c, 0) for c in CHEMICALS}
        return doses == want
    nonzero = {c for c, v in doses.items() if v > 0}          # relaxed: same chemicals, any amounts
    return nonzero == set(pattern)


def detect_pairs(records, gap_max, mode):
    """Return list of (index_a, index_b, gap) on records sorted by washer and start time."""
    pairs, used = [], set()
    by_washer = defaultdict(list)
    for i, r in enumerate(records):
        by_washer[r["washer"]].append(i)
    for w, idxs in by_washer.items():
        idxs.sort(key=lambda i: records[i]["start"])
        pat = PATTERNS.get(records[idxs[0]]["capacity_kg"])
        if not pat:
            continue                                            # e.g. the 26 kg washer: no split pattern known
        for a, b in zip(idxs, idxs[1:]):
            ra, rb = records[a], records[b]
            if a in used or b in used:
                continue
            if not (matches(ra, pat["A"], mode) and matches(rb, pat["B"], mode)):
                continue
            if ra["start"].date() != rb["start"].date():
                continue
            gap = (rb["start"] - ra["start"]).total_seconds() / 60 - ra["run_min"]
            if 0 <= gap <= gap_max:
                pairs.append((a, b, round(gap, 1)))
                used.update((a, b))
    return pairs


# --------------------------------------------------------------------------- writing
def write_csv(path, rows, fields=None):
    rows = list(rows)
    fields = fields or (list(rows[0].keys()) if rows else [])
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.DictWriter(f, fieldnames=fields)
        wr.writeheader()
        for r in rows:
            wr.writerow({k: (r[k].strftime("%Y-%m-%d %H:%M") if isinstance(r[k], datetime) else r[k]) for k in fields})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--washer", action="append", required=True, metavar="N=FILE:CAPACITY_KG")
    ap.add_argument("--chemical", help="Clax 'Chemical' report (PDF or text)")
    ap.add_argument("--year", type=int, default=2025)
    ap.add_argument("--out", default="results")
    ap.add_argument("--gap-max", type=float, default=3.0, help="max minutes between end of A and start of B")
    ap.add_argument("--mode", choices=["strict", "relaxed"], default="strict",
                    help="strict = exact dose values; relaxed = same chemicals, any amounts")
    ap.add_argument("--patterns", help="JSON file overriding the split patterns {capacity:{A:{..},B:{..}}}")
    args = ap.parse_args()

    if args.patterns:
        for cap, pat in json.loads(Path(args.patterns).read_text()).items():
            PATTERNS[int(cap)] = pat
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    records, qa = [], []
    for spec in args.washer:
        n, rest = spec.split("=", 1)
        path, cap = rest.rsplit(":", 1)
        recs, declared, unmatched = parse_washer(path, int(n), int(cap), args.year)
        records += recs
        qa.append((int(n), int(cap), len(recs), declared, unmatched))

    # --- flags and pair detection
    for r in records:
        r["error_suspect"] = int(r["run_min"] > ERROR_RUNTIME_MIN or r["excess_min"] < 0)
        r["pair_id"], r["pair_role"] = "", ""
    pairs = detect_pairs(records, args.gap_max, args.mode)
    for k, (a, b, gap) in enumerate(pairs, 1):
        records[a].update(pair_id=k, pair_role="A")
        records[b].update(pair_id=k, pair_role="B")

    # --- merged cycles: pair rows summed into one cycle, other records unchanged
    merged = []
    partner = {a: b for a, b, _ in pairs}
    for i, r in enumerate(records):
        if r["pair_role"] == "B":
            continue
        row = dict(r)
        if r["pair_role"] == "A":
            b = records[partner[i]]
            for c in CHEMICALS:
                row[f"ml_{c}"] += b[f"ml_{c}"]
            row["run_min"] += b["run_min"]
            row["nominal_kg"] = r["nominal_kg"]          # one load, counted once
        merged.append(row)

    # --- tables
    fields = ["washer", "capacity_kg", "start", "classification", "programme", "run_min", "nominal_kg",
              "excess_min", "turnaround_min"] + [f"ml_{c}" for c in CHEMICALS] + ["error_suspect", "pair_id", "pair_role"]
    write_csv(out / "records_all.csv", records, fields)
    write_csv(out / "cycles_merged.csv", merged, fields)
    write_csv(out / "pairs.csv", [
        {"pair_id": k, "washer": records[a]["washer"], "start_A": records[a]["start"], "run_A": records[a]["run_min"],
         "start_B": records[b]["start"], "run_B": records[b]["run_min"], "gap_min": g,
         "turnaround_B_reported": records[b]["turnaround_min"]} for k, (a, b, g) in enumerate(pairs, 1)])

    by_w = []
    for n, cap, nrec, declared, unmatched in sorted(qa):
        mw = [r for r in merged if r["washer"] == n]
        by_w.append({"washer": n, "capacity_kg": cap, "records_parsed": nrec, "records_declared_in_report": declared,
                     "unmatched_rows": unmatched, "pairs_merged": sum(1 for p in pairs if records[p[0]]["washer"] == n),
                     "cycles_after_merge": len(mw), "nominal_kg_after_merge": sum(r["nominal_kg"] for r in mw),
                     "nominal_kg_before_merge": sum(r["nominal_kg"] for r in records if r["washer"] == n),
                     "error_suspect_records": sum(r["error_suspect"] for r in records if r["washer"] == n)})
    write_csv(out / "summary_by_washer.csv", by_w)

    prog = defaultdict(lambda: {"cycles": 0, "nominal_kg": 0, "est_kg_low": 0.0, "est_kg_high": 0.0,
                                **{f"L_{c}": 0.0 for c in CHEMICALS}})
    for r in merged:
        key = (r["washer"], r["capacity_kg"], r["classification"], r["programme"])
        d = prog[key]
        lo, hi = LOAD_FACTORS.get(r["programme"], (0.8, 0.8))
        d["cycles"] += 1
        d["nominal_kg"] += r["nominal_kg"]
        d["est_kg_low"] += r["nominal_kg"] * lo
        d["est_kg_high"] += r["nominal_kg"] * hi
        for c in CHEMICALS:
            d[f"L_{c}"] += r[f"ml_{c}"] / 1000
    write_csv(out / "inventory_by_programme.csv", [
        {"washer": k[0], "capacity_kg": k[1], "classification": k[2], "programme": k[3],
         **{kk: round(v, 3) for kk, v in d.items()}} for k, d in sorted(prog.items(), key=lambda x: str(x[0]))])

    monthly = defaultdict(lambda: Counter())
    for r in records:
        mkey = (r["washer"], r["start"].month)
        monthly[mkey]["records"] += 1
        if r["pair_role"] == "A":
            monthly[mkey]["pairs"] += 1
    write_csv(out / "monthly_summary.csv", [
        {"washer": k[0], "month": k[1], "records": v["records"], "pairs": v["pairs"]} for k, v in sorted(monthly.items())])

    # --- chemical reconciliation
    rec_L = {c: sum(r[f"ml_{c}"] for r in records) / 1000 for c in CHEMICALS}
    rec_rows, chem = [], parse_chemical_report(args.chemical) if args.chemical else {}
    for c in CHEMICALS:
        rep = chem.get(c, {}).get("litres")
        rec_rows.append({"chemical": c, "records_L": round(rec_L[c], 2), "report_L": rep if rep is not None else "",
                         "diff_pct": round((rec_L[c] - rep) / rep * 100, 2) if rep else ""})
    tot_rec, tot_rep = sum(rec_L.values()), sum(v["litres"] for v in chem.values())
    rec_rows.append({"chemical": "TOTAL", "records_L": round(tot_rec, 2), "report_L": round(tot_rep, 2) if chem else "",
                     "diff_pct": round((tot_rec - tot_rep) / tot_rep * 100, 2) if tot_rep else ""})
    write_csv(out / "chemical_reconciliation.csv", rec_rows)

    # --- QA report
    n_rec, n_pairs = len(records), len(pairs)
    gaps = [g for _, _, g in pairs]
    lines = [f"# Clax pipeline QA report (mode={args.mode}, gap_max={args.gap_max} min)", "",
             f"- Records parsed: {n_rec} (declared in reports: {sum(q[3] for q in qa)})",
             f"- Unmatched record-like rows: {sum(q[4] for q in qa)}",
             f"- Split pairs merged: {n_pairs}; cycles after merge: {n_rec - n_pairs} ({-n_pairs / n_rec:.1%})",
             f"- Nominal kg before / after merge: {sum(r['nominal_kg'] for r in records):,} / "
             f"{sum(r['nominal_kg'] for r in merged):,}",
             f"- Chemical total (records / report, L): {tot_rec:,.1f} / {tot_rep:,.1f}",
             f"- Pair gap minutes: mean {statistics.mean(gaps):.2f}, max {max(gaps)}" if gaps else "- No pairs found",
             f"- Suspected error records (run time > {ERROR_RUNTIME_MIN} min or negative excess): "
             f"{sum(r['error_suspect'] for r in records)}", "",
             "## Checks to read before using the numbers",
             "- 'records_declared_in_report' must equal 'records_parsed' for every washer.",
             "- A per-chemical difference of more than a few percent in chemical_reconciliation.csv means the dose-column "
             "mapping (STYLE_B_MAP) is wrong for that washer.",
             "- nominal_kg is the machine capacity printed in the report, not the measured load; "
             "inventory_by_programme.csv applies the ASSUMED load factors to give a low/high estimate.",
             "- Only the Cold Washing split pattern was tested; other programmes may also be split."]
    (out / "qa_report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
