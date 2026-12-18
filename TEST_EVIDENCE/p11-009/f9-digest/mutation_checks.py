"""F9 completion and the PR #58 LOW follow-up: each mutant must make the regression tests fail."""
import os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src/uao/evaluation.py"
TESTS = ["tests/test_evaluation_review_fixes.py", "-k", "f9 or f17_a_case_scoped"]
MUTANTS = {
    "M1 script hash left out of the digest": ("    if sub:  # review F9", "    if False:  # review F9"),
    "M2 interpreter version enters the digest": ('"script_sha256": sub.get("script_sha256")}',
                                                 '"script_sha256": sub.get("script_sha256"), "v": sub.get("version")}'),
    "M3 no case key falls back to output-only label": ('            if not where["case_id"] or not where["input_sha256"]:',
                                                       "            if False:"),
}
orig = SRC.read_text(); killed = 0
try:
    for name, (old, new) in MUTANTS.items():
        assert old in orig, name
        SRC.write_text(orig.replace(old, new, 1))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TESTS], cwd=ROOT,
                           capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
        killed += r.returncode != 0
        print(("KILLED  " if r.returncode else "SURVIVED") + " " + name)
finally:
    SRC.write_text(orig)
print(f"{killed}/{len(MUTANTS)} mutants killed"); sys.exit(0 if killed == len(MUTANTS) else 1)
