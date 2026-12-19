"""F9 completion and the PR #58 LOW follow-up: each mutant must make the regression tests fail."""
import os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src/uao/evaluation.py"
TESTS = ["tests/test_evaluation_review_fixes.py", "-k", "f9 or f17_a_case_scoped or pr61"]  # includes pr61r2
MUTANTS = {
    "M1 script hash left out of the digest": ("    if sub:  # review F9", "    if False:  # review F9"),
    "M2 interpreter version enters the digest": ('"code_identity": sub.get("code_identity")}',
                                                 '"code_identity": sub.get("code_identity"), "v": sub.get("version")}'),
    "M3 no case key falls back to output-only label": ('            if not where["case_id"] or not where["input_sha256"]:',
                                                       "            if False:"),
    "M4 interpreter flags hide the script": ("            if ch in _PY_NOARG_FLAGS:", "            if False:"),
    "M5 python -m is not resolved": ("                path = _module_file(module, real)", "                path = None"),
    "M6 a direct tool binds no hash": ('    if out.get("executable_sha256"):  # command0', "    if False:  # command0"),
    "M7 UNVERIFIED identity may still PASS": ('sub_prov.get("code_identity") != "VERIFIED" and', "False and"),
    "M8 digest ignores the code files": ('"code_files": sub.get("code_files"),', '"code_files": None,'),
    # round 2 (uooouy review of f7177e3)
    "R1 -m resolved from the harness cwd and sys.path": ("    paths = _interpreter_sys_path(real)",
                                                         "    paths = [os.getcwd(), *sys.path]"),
    "R2 a data file makes the identity VERIFIED": ('out["code_identity"] = "VERIFIED" if entry is not None else',
                                                   'out["code_identity"] = "VERIFIED" if files else'),
    "R3 run-time path rule ignored": ('    if ("/" in arg or arg.endswith(".py")) and os.path.exists(arg) and Path(arg).is_file():',
                                      "    if os.path.exists(arg) and Path(arg).is_file():"),
    "R4 untrusted interpreter asked for sys.path": (
        "    if real is None or real.parent not in trusted or not _PY_RE.fullmatch(real.name):\n        return None\n    with",
        "    if real is None:\n        return None\n    with"),
    "R5 other interpreters treated as the tool": ("    if name in _OTHER_INTERPRETERS:", "    if False:"),
    "R6 stdin code accepted silently": ('        if tok == "-":\n            return None', '        if False:\n            return None'),
    "R7 argument files left out of the digest": (
        '            files.append({"arg": arg, "sha256": _file_sha256(_runtime_path(arg)), "role": "argument"})',
        "            pass"),
    "R8 unknown long option accepted": ('            return None, f"python: option {tok!r} is not understood"',
                                        "            i += 1\n            continue"),
}
orig = SRC.read_text(); killed = 0
try:
    for name, (old, new) in MUTANTS.items():
        assert orig.count(old) == 1, name
        SRC.write_text(orig.replace(old, new, 1))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TESTS], cwd=ROOT,
                           capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
        killed += r.returncode == 1  # only a test failure counts; a crash or hang is not a kill
        print(("KILLED  " if r.returncode == 1 else f"SURVIVED(rc={r.returncode})") + " " + name)
finally:
    SRC.write_text(orig)
print(f"{killed}/{len(MUTANTS)} mutants killed"); sys.exit(0 if killed == len(MUTANTS) else 1)
