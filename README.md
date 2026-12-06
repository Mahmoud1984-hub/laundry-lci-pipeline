# laundry-lci-pipeline

Open Python workflow that turns Clax DF1 "Cycle Records Report" files and the Clax "Chemical" report of a hospital
laundry into a reconciled life cycle inventory (LCI) with documented data-quality checks. Built for the in-house laundry
of Shefaa Al-Orman Oncology Hospital (Luxor, Egypt), records for 2025.

## What it does
1. Parses cycle records per washer (PDF through `pdftotext -layout`, or a text export).
2. Reconciles record-level chemical totals with the chemical report (per chemical).
3. Detects Cold Washing cycles logged in two parts (complementary dose patterns, 0-3 min gap), merges them with doses
   summed, and reports sensitivity (`--gap-max`, `--mode relaxed`).
4. Flags implausible run times, estimates actual mass from stated load factors (ASSUMPTIONS in the code).
5. `olca_export.py` writes programme-level inventory processes as an openLCA JSON-LD package (untested in openLCA).

## Requirements
Python 3.8+ (standard library only) and poppler's `pdftotext` for PDF input.

## Quick start (synthetic example, no hospital data)
    python3 tests/test_smoke.py
    python3 clax_pipeline.py --washer 2=example/washer2_synthetic.txt:45 --chemical example/chemical_synthetic.txt --out out

## Real data
    python3 clax_pipeline.py --washer 1=w1.pdf:26 --washer 2=w2.pdf:45 --washer 3=w3.pdf:45 \
        --chemical Chemical.pdf --year 2025 --out results --gap-max 3 --mode strict
    python3 olca_export.py --results results --out openlca_export

`results_2025_aggregated/` holds the aggregated 2025 tables (no record-level data). Raw reports are not published.

## Limits
* Recorded weight is nominal machine capacity, not measured load.
* Dose-column order and split patterns are specific to this installation; check `chemical_reconciliation.csv`
  (a per-chemical difference above a few percent means a mapping problem).
* Only the Cold Washing split pattern was tested.
* Water, wastewater, motor electricity, drying and ironing are not modelled.

## Licence and citation
MIT (code). See `LICENSE` and `CITATION.cff` (placeholders to complete before release).
