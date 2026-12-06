# laundry-lci-pipeline

Open Python workflow that turns Clax DF1 "Cycle Records Report" files and the Clax "Chemical" report of a hospital laundry into a reconciled life cycle inventory (LCI) with documented data-quality checks. Built for the in-house laundry of Shefaa Al-Orman Oncology Hospital (Luxor, Egypt), covering 2025 operational records.

## What it does
* Parses cycle records per washer (PDF via `pdftotext -layout`, or plain text export).
* Reconciles record-level chemical totals against the periodic chemical report (per chemical).
* Detects split **Cold Washing** cycles logged in two parts (complementary dose patterns within a 0–3 min gap), merges them with summed doses, and reports sensitivity (`--gap-max`, `--mode relaxed`).
* Flags implausible run times and estimates actual laundered mass from stated load factors (`ASSUMPTIONS` in the code).
* `olca_export.py` writes programme-level inventory processes as an openLCA JSON-LD package (untested in openLCA).

## Requirements
* Python 3.8+ (standard library only; no external Python dependencies).
* Poppler's `pdftotext` utility (required only when parsing PDF inputs).

## Quick start (synthetic example, no hospital data)
```bash
python3 tests/test_smoke.py
python3 clax_pipeline.py --washer 2=example/washer2_synthetic.txt:45 --chemical example/chemical_synthetic.txt --out out

## Real data workflow
```bash
python3 clax_pipeline.py --washer 1=w1.pdf:26 --washer 2=w2.pdf:45 --washer 3=w3.pdf:45 \
    --chemical Chemical.pdf --year 2025 --out results --gap-max 3 --mode strict
python3 olca_export.py --results results --out openlca_export
