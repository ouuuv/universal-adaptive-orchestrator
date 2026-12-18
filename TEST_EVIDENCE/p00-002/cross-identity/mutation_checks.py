"""Mutation checks for tools/cross_identity_review.py: each weakening of the rule must make the tests fail."""
import subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "tools/cross_identity_review.py"
MUTANTS = {
    "M1 no SHA-race comparison": ("        if expected != head_sha:", "        if False:"),
    "M2 unknown state accepted": ("    if state not in KNOWN_STATES:", "    if False:"),
    "M3 stale approval accepted": ('    if latest["commit_id"] != head_sha:', "    if False:"),
    "M4 any reviewer counts": ('r["login"] == required and', "True and"),
    "M5 self-approval allowed": ('    if any(r["login"] == author and', "    if False and any(r[\"login\"] == author and"),
    "M6 first page only": ("            url = match.group(1) if match else None", "            url = None"),
    "M7 HTTP errors ignored": ("        if status != 200:", "        if False:"),
    "M8 latest-decisive ignored": ('    if latest["state"] != "APPROVED":', "    if False:"),
    "M9 dismissed treated as approval": ('DECISIVE_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED"})',
                                         'DECISIVE_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})'),
}
original = TOOL.read_text()
killed = 0
try:
    for name, (old, new) in MUTANTS.items():
        assert original.count(old) >= 1, name
        TOOL.write_text(original.replace(old, new, 1))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                            "tests/test_cross_identity_review.py"], cwd=ROOT, capture_output=True, text=True)
        ok = r.returncode != 0
        killed += ok
        print(f"{'KILLED ' if ok else 'SURVIVED'} {name}")
finally:
    TOOL.write_text(original)
print(f"{killed}/{len(MUTANTS)} mutants killed")
sys.exit(0 if killed == len(MUTANTS) else 1)
