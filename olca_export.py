#!/usr/bin/env python3
"""
olca_export.py - build an openLCA (olca-schema v2, JSON-LD zip) laundry inventory from clax_pipeline results.

Reads  <results>/inventory_by_programme.csv   (made by clax_pipeline.py)
Writes <out>/laundry_lci_openlca.zip         JSON-LD package to import in openLCA (File > Import > JSON-LD)
       <out>/exchanges_long.csv, parameters.csv, scenario_balance.csv   (same content, flat, for checking)

Model (functional unit: 1 kg dry linen laundered)
  * one unit process per washer size x programme: chemicals + heater electricity + diesel for the hot-water supply
  * one mixing process per washer size ("hospital mix"), weighted by estimated annual linen mass
  * input parameters let you vary, inside openLCA, the load factor, the hot-water switch (1 = 2025 situation,
    0 = cold-water feed), boiler efficiency, distribution loss.
Background data (electricity grid, diesel, chemical production) is NOT included: link the product flows to
providers (e.g. ecoinvent) after import.

NOT TESTED in openLCA (not available where this was written). Import into an empty test database first.
"""
import argparse
import csv
import json
import math
import re
import uuid
import zipfile
from collections import defaultdict
from pathlib import Path

NS = uuid.UUID("6f0c8a52-3b1e-4c53-9d0e-5a1b6a0c1a11")      # fixed namespace -> reproducible IDs


def uid(*parts):
    return str(uuid.uuid5(NS, "|".join(map(str, parts))))


CHEMICALS = ["Neutrapur", "Soft Extra", "Alfa", "Sonril", "Color", "Hypo", "Build Lite", "Sept"]
CHEM_FULL = {"Neutrapur": "Clax Neutrapur", "Soft Extra": "Clax Soft Extra", "Alfa": "Clax Alfa",
             "Sonril": "Clax Sonril Ultra", "Color": "Clax 200 Color", "Hypo": "Clax Hypo",
             "Build Lite": "Clax Build Lite", "Sept": "Clax Sept"}

# ASSUMPTION - heater electricity per cycle on the 45 kg machines (kWh), from the maintenance table:
#   (cold-water feed, saving when hot water is supplied).  Programme 3 saving corrected to 6.0 - 3.42 = 2.58.
HEATER = {13: (1.2, 0.8), 1: (6.0, 1.2), 3: (6.0, 2.58)}
# ASSUMPTION - central heating: diesel boiler (stated), efficiency/loss/LHV are placeholders to be replaced.
BOILER_EFF, DIST_LOSS, DIESEL_LHV_MJ_PER_L = 0.80, 0.10, 35.8
# ASSUMPTION - load factors (actual/nominal kg): see clax_pipeline.LOAD_FACTORS
LOAD = {1: (0.80, 0.80), 3: (0.80, 0.80), 10: (0.80, 0.80), 13: (0.35, 0.62)}
MIN_CYCLES = 3                                              # skip programmes with fewer cycles in a group


def ref(t, i, name, **kw):
    return {"@type": t, "@id": i, "name": name, **kw}


def build(results_dir, out_dir):
    rows = list(csv.DictReader(open(Path(results_dir) / "inventory_by_programme.csv", encoding="utf-8-sig")))
    groups = defaultdict(lambda: defaultdict(lambda: {"cycles": 0, "est_mid": 0.0, **{c: 0.0 for c in CHEMICALS}}))
    for r in rows:
        if not r["programme"]:
            continue
        g, p = int(r["capacity_kg"]), int(r["programme"])
        d = groups[g][p]
        d["cycles"] += int(r["cycles"])
        d["est_mid"] += (float(r["est_kg_low"]) + float(r["est_kg_high"])) / 2
        for c in CHEMICALS:
            d[c] += float(r[f"L_{c}"])

    # ---------- reference data (own IDs; import creates them next to any standard units in your database)
    ug = {
        "mass": ("Units of mass (laundry model)", [("kg", 1, True), ("g", 0.001, False), ("t", 1000, False)], "Mass"),
        "vol": ("Units of volume (laundry model)", [("L", 1, True), ("mL", 0.001, False), ("m3", 1000, False)], "Volume"),
        "energy": ("Units of energy (laundry model)", [("kWh", 1, True), ("MJ", 1 / 3.6, False)], "Energy"),
    }
    files, fp, units = {}, {}, {}
    for k, (ugname, ulist, fpname) in ug.items():
        ug_id, fp_id = uid("ug", k), uid("fp", k)
        ug_ref = ref("UnitGroup", ug_id, ugname)
        fp_ref = ref("FlowProperty", fp_id, fpname)
        files[f"unit_groups/{ug_id}.json"] = {
            **ug_ref, "defaultFlowProperty": fp_ref,
            "units": [{"@type": "Unit", "@id": uid("unit", k, n), "name": n, "conversionFactor": f, "isRefUnit": isref}
                      for n, f, isref in ulist]}
        files[f"flow_properties/{fp_id}.json"] = {**fp_ref, "flowPropertyType": "PHYSICAL_QUANTITY", "unitGroup": ug_ref}
        fp[k] = fp_ref
        units[k] = {n: ref("Unit", uid("unit", k, n), n) for n, _, _ in ulist}

    flows = {}

    def flow(key, name, kind, desc=""):
        if key in flows:
            return flows[key]
        fid = uid("flow", key)
        fref = ref("Flow", fid, name, flowType="PRODUCT_FLOW")
        files[f"flows/{fid}.json"] = {
            **fref, "description": desc,
            "flowProperties": [{"@type": "FlowPropertyFactor", "conversionFactor": 1.0, "isRefFlowProperty": True,
                                "flowProperty": fp[kind]}]}
        flows[key] = (fref, kind)
        return flows[key]

    ex_rows, par_rows, proc_refs = [], [], {}

    def exch(internal, fl, amount, is_input, qref=False, formula=None, provider=None, comment=""):
        fref, kind = fl
        unit = {"mass": "kg", "vol": "L", "energy": "kWh"}[kind]
        e = {"@type": "Exchange", "internalId": internal, "isInput": is_input, "isQuantitativeReference": qref,
             "flow": fref, "unit": units[kind][unit], "flowProperty": fp[kind], "amount": amount}
        if formula:
            e["amountFormula"] = formula
        if provider:
            e["defaultProvider"] = provider
        if comment:
            e["description"] = comment
        return e

    # ---------- unit processes
    for g in sorted(groups):
        for p in sorted(groups[g]):
            d = groups[g][p]
            if d["cycles"] < MIN_CYCLES:
                continue
            lo, hi = LOAD[p]
            lf = round((lo + hi) / 2, 4)
            pid = uid("process", g, p)
            out_flow = flow(("linen", g, p), f"Laundered linen, programme {p}, {g} kg washers", "mass")
            params = [("cap_kg", g, "nominal machine capacity (kg)", None),
                      ("load_factor", lf, (f"actual/nominal load; plausible range {lo}-{hi}" if lo != hi else f"actual/nominal load, assumed {lo} (no range available)"),
                       (lo, hi) if lo != hi else None)]
            heat = g == 45 and p in HEATER
            if heat:
                cold, save = HEATER[p]
                params += [("hot_water_supply", 1, "1 = centrally heated water supplied (2025); 0 = cold-water feed", None),
                           ("heater_kwh_cold", cold, "heater electricity per cycle with cold feed (kWh)", None),
                           ("heater_saving_kwh", save, "heater electricity saved per cycle with hot feed (kWh)", None),
                           ("boiler_eff", BOILER_EFF, "ASSUMPTION boiler efficiency", None),
                           ("dist_loss", DIST_LOSS, "ASSUMPTION distribution loss fraction", None),
                           ("diesel_lhv_MJ_L", DIESEL_LHV_MJ_PER_L, "ASSUMPTION diesel lower heating value (MJ/L)", None)]
            pv = {n: v for n, v, _, _ in params}
            cap_lf = pv["cap_kg"] * pv["load_factor"]
            exchanges = [exch(1, out_flow, 1.0, False, qref=True)]
            n = 2
            for c in CHEMICALS:
                ml = round(d[c] * 1000 / d["cycles"], 4)       # same rounded value in amount and formula
                if ml <= 0:
                    continue
                f = flow(("chem", c), CHEM_FULL[c], "vol", "Clax dosing product; amounts in litres of product")
                formula = f"{ml:.4f}/1000/(cap_kg*load_factor)"
                exchanges.append(exch(n, f, ml / 1000 / cap_lf, True, formula=formula,
                                      comment=f"mean {ml:.1f} mL per cycle over {d['cycles']} merged cycles"))
                n += 1
            if heat:
                el = flow(("elec",), "Electricity, heater of washer (grid; link to provider)", "energy")
                f_el = "(heater_kwh_cold-hot_water_supply*heater_saving_kwh)/(cap_kg*load_factor)"
                exchanges.append(exch(n, el, (pv["heater_kwh_cold"] - pv["heater_saving_kwh"]) / cap_lf, True, formula=f_el))
                n += 1
                dl = flow(("diesel",), "Diesel burned in central boiler (link to provider)", "vol")
                f_di = ("hot_water_supply*heater_saving_kwh*3.6/(boiler_eff*(1-dist_loss)*diesel_lhv_MJ_L)"
                        "/(cap_kg*load_factor)")
                di = pv["heater_saving_kwh"] * 3.6 / (BOILER_EFF * (1 - DIST_LOSS) * DIESEL_LHV_MJ_PER_L) / cap_lf
                exchanges.append(exch(n, dl, di, True, formula=f_di,
                                      comment="heat displaced from the heater, assumed 1:1 (heater efficiency 100%)"))
                n += 1
            desc = (f"Programme {p} on {g} kg washers, 2025 records ({d['cycles']} cycles after merging split records). "
                    "Per 1 kg dry linen using the load_factor parameter (nominal capacity x load factor). "
                    "Not included: water, wastewater, motor electricity, drying, ironing, linen transport. "
                    + ("" if heat else "No heater data for this programme/washer: heating not modelled."))
            proc = {"@type": "Process", "@id": pid, "name": f"Laundering, programme {p}, {g} kg washers",
                    "processType": "UNIT_PROCESS", "description": desc, "exchanges": exchanges,
                    "parameters": [{"@type": "Parameter", "name": nme, "value": val, "isInputParameter": True,
                                    "parameterScope": "PROCESS_SCOPE", "description": dsc,
                                    **({"uncertainty": {"distributionType": "UNIFORM_DISTRIBUTION",
                                                        "minimum": unc[0], "maximum": unc[1]}} if unc else {})}
                                   for nme, val, dsc, unc in params]}
            files[f"processes/{pid}.json"] = proc
            proc_refs[(g, p)] = (ref("Process", pid, proc["name"]), out_flow)
            for e in exchanges:
                ex_rows.append({"process": proc["name"], "flow": e["flow"]["name"], "input": e["isInput"],
                                "amount": e["amount"], "unit": e["unit"]["name"], "formula": e.get("amountFormula", "")})
            for nme, val, dsc, unc in params:
                par_rows.append({"process": proc["name"], "parameter": nme, "value": val,
                                 "uncertainty": f"uniform {unc[0]}-{unc[1]}" if unc else "", "note": dsc})

    # ---------- mixing process per washer size
    for g in sorted(groups):
        members = [(p, groups[g][p]["est_mid"]) for p in sorted(groups[g]) if (g, p) in proc_refs]
        tot = sum(m for _, m in members)
        mix_flow = flow(("mix", g), f"Laundered linen, hospital mix, {g} kg washers", "mass")
        exchanges = [exch(1, mix_flow, 1.0, False, qref=True)]
        for k, (p, m) in enumerate(members, 2):
            pref, oflow = proc_refs[(g, p)]
            exchanges.append(exch(k, oflow, m / tot, True, provider=pref,
                                  comment="share of estimated annual linen mass (mid load factor)"))
        mid = uid("process", g, "mix")
        proc = {"@type": "Process", "@id": mid, "name": f"Laundering, hospital mix 2025, {g} kg washers",
                "processType": "UNIT_PROCESS", "exchanges": exchanges,
                "description": "Programme processes weighted by estimated annual linen mass (cycles x nominal kg x "
                               "mid load factor). Programmes with fewer than 3 cycles are omitted, shares renormalised."}
        files[f"processes/{mid}.json"] = proc
        for e in exchanges:
            ex_rows.append({"process": proc["name"], "flow": e["flow"]["name"], "input": e["isInput"],
                            "amount": e["amount"], "unit": e["unit"]["name"], "formula": ""})

    # ---------- scenario balance (annual, 45 kg washers), flat file for checking before openLCA
    bal = []
    cyc = {p: groups[45][p]["cycles"] for p in groups.get(45, {})}
    for scen, hot in (("cold-water feed", 0), ("hot-water supply (2025)", 1)):
        elec = sum(cyc.get(p, 0) * (c - hot * s) for p, (c, s) in HEATER.items())
        diesel = sum(cyc.get(p, 0) * hot * s * 3.6 / (BOILER_EFF * (1 - DIST_LOSS) * DIESEL_LHV_MJ_PER_L)
                     for p, (c, s) in HEATER.items())
        bal.append({"scenario": scen, "heater_electricity_kWh_per_year": round(elec), "diesel_L_per_year": round(diesel),
                    "cycles_with_heater_data": sum(cyc.get(p, 0) for p in HEATER),
                    "cycles_without_heater_data": sum(v for p, v in cyc.items() if p not in HEATER)})

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    zpath = out / "laundry_lci_openlca.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("olca-schema.json", json.dumps({"version": 2}))
        for name, obj in files.items():
            z.writestr(name, json.dumps({"@context": "http://greendelta.github.io/olca-schema/context.jsonld", **obj},
                                        ensure_ascii=False, indent=1))
    for name, data in (("exchanges_long.csv", ex_rows), ("parameters.csv", par_rows), ("scenario_balance.csv", bal)):
        with open(out / name, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(data[0].keys()))
            w.writeheader()
            w.writerows(data)
    return zpath, bal


# ---------------------------------------------------------------------- validation
def validate(zpath):
    """Check references, formulas and mix shares inside the package. Returns a list of problems."""
    problems, objs, ids = [], {}, set()
    with zipfile.ZipFile(zpath) as z:
        for n in z.namelist():
            if n.endswith(".json") and "/" in n:
                o = json.loads(z.read(n))
                objs[n] = o
                ids.add(o["@id"])
    for n, o in objs.items():
        if n.startswith("processes/"):
            pv = {p["name"]: p["value"] for p in o.get("parameters", [])}
            qrefs = [e for e in o["exchanges"] if e["isQuantitativeReference"]]
            if len(qrefs) != 1:
                problems.append(f"{o['name']}: {len(qrefs)} quantitative references")
            for e in o["exchanges"]:
                for key in ("flow", "unit", "flowProperty", "defaultProvider"):
                    if key in e and key != "unit" and e[key]["@id"] not in ids:
                        problems.append(f"{o['name']}: missing {key} {e[key]['name']}")
                if "amountFormula" in e:
                    expr = e["amountFormula"]
                    if not re.fullmatch(r"[0-9a-zA-Z_.+\-*/() ]+", expr):
                        problems.append(f"{o['name']}: odd formula {expr}")
                        continue
                    val = eval(expr, {"__builtins__": {}}, pv)
                    if not math.isclose(val, e["amount"], rel_tol=1e-6):
                        problems.append(f"{o['name']}: formula {expr} = {val} != amount {e['amount']}")
            if o["name"].startswith("Laundering, hospital mix"):
                s = sum(e["amount"] for e in o["exchanges"] if e["isInput"])
                if not math.isclose(s, 1.0, rel_tol=1e-9):
                    problems.append(f"{o['name']}: shares sum to {s}")
    return problems


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default="results_strict", help="folder written by clax_pipeline.py")
    ap.add_argument("--out", default="openlca_export")
    a = ap.parse_args()
    zp, balance = build(a.results, a.out)
    probs = validate(zp)
    print("package:", zp)
    for b in balance:
        print(b)
    print("validation:", "OK" if not probs else probs)
