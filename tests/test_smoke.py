"""Smoke test on the synthetic example: expects 16 records, 5 split pairs, 11 cycles. Run: python3 tests/test_smoke.py"""
import subprocess, sys, tempfile, pathlib
root = pathlib.Path(__file__).resolve().parent.parent
with tempfile.TemporaryDirectory() as out:
    r = subprocess.run([sys.executable, "-I", str(root / "clax_pipeline.py"),
                        "--washer", f"2={root/'example'/'washer2_synthetic.txt'}:45",
                        "--chemical", str(root / "example" / "chemical_synthetic.txt"), "--out", out],
                       capture_output=True, text=True, check=True)
assert "Records parsed: 16 (declared in reports: 16)" in r.stdout, r.stdout
assert "Split pairs merged: 5; cycles after merge: 11" in r.stdout, r.stdout
print("smoke test passed")
