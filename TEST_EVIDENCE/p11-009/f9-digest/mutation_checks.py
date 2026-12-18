"""F9 completion and the PR #58 LOW follow-up: each mutant must make the regression tests fail."""
import os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src/uao/evaluation.py"
TESTS = ["tests/test_evaluation_review_fixes.py", "-k", "f9 or f17_a_case_scoped or pr61"]
MUTANTS = {
    "M1 script hash left out of the digest": ("    if sub:  # review F9", "    if False:  # review F9"),
    "M2 interpreter version enters the digest": ('"code_identity": sub.get("code_identity")}',
                                                 '"code_identity": sub.get("code_identity"), "v": sub.get("version")}'),
    "M3 no case key falls back to output-only label": ('            if not where["case_id"] or not where["input_sha256"]:',
                                                       "            if False:"),
    "M4 only command[1] is hashed (flags hide the script)": ('        elif not arg.startswith("-") and Path(arg).is_file():',
                                                           '        elif i == 0 and Path(arg).is_file():'),
    "M5 python -m is not resolved": ('        if interpreter and i > 0 and args[i - 1] == "-m":',
                                     '        if False:'),
    "M6 a direct tool binds no hash": ('    if not interpreter and out["executable_sha256"]:', '    if False:'),
    "M7 UNVERIFIED identity may still PASS": ('sub_prov.get("code_identity") != "VERIFIED" and', 'False and'),
    "M8 digest ignores the code files": ('"code_files": sub.get("code_files"),', '"code_files": None,'),
}
orig = SRC.read_text(); killed = 0
try:
    for name, (old, new) in MUTANTS.items():
        assert old in orig, name
        SRC.write_text(orig.replace(old, new, 1))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TESTS], cwd=ROOT,
                           capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
        killed += r.returncode == 1  # only a test failure counts; a crash or hang is not a kill
        print(("KILLED  " if r.returncode == 1 else f"SURVIVED(rc={r.returncode})") + " " + name)
finally:
    SRC.write_text(orig)
print(f"{killed}/{len(MUTANTS)} mutants killed"); sys.exit(0 if killed == len(MUTANTS) else 1)
