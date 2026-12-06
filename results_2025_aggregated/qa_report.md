# Clax pipeline QA report (mode=strict, gap_max=3.0 min)

- Records parsed: 7672 (declared in reports: 7672)
- Unmatched record-like rows: 0
- Split pairs merged: 1192; cycles after merge: 6480 (-15.5%)
- Nominal kg before / after merge: 304,276 / 250,636
- Chemical total (records / report, L): 2,834.2 / 2,848.4
- Pair gap minutes: mean 0.55, max 3.0
- Suspected error records (run time > 300 min or negative excess): 249

## Checks to read before using the numbers
- 'records_declared_in_report' must equal 'records_parsed' for every washer.
- A per-chemical difference of more than a few percent in chemical_reconciliation.csv means the dose-column mapping (STYLE_B_MAP) is wrong for that washer.
- nominal_kg is the machine capacity printed in the report, not the measured load; inventory_by_programme.csv applies the ASSUMED load factors to give a low/high estimate.
- Only the Cold Washing split pattern was tested; other programmes may also be split.