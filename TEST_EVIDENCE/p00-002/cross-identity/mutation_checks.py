"""Mutation checks for tools/cross_identity_review.py.

A mutant counts as KILLED only if pytest exits with 1 (tests ran and at least one failed). Exit 2-5 (collection
error, interruption, usage error, no tests) counts as CRASH, and a run longer than 300 s counts as TIMEOUT. Both
are reported separately and fail this script, so a syntax error or a hang is never counted as a kill.
"""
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
    "X4 no page limit": ("            if pages > self.max_pages:", "            if False:"),
    "X6 merged PRs not bound to the listed SHA": (
        "expected_head_sha=listed_sha, commits=gh.get_list(f\"pulls/{number}/commits\"))\n        merged_results",
        "commits=gh.get_list(f\"pulls/{number}/commits\"))\n        merged_results"),
    "X10 reviews need not be a list": ("    if not isinstance(reviews, list):", "    if False:"),
    "I1 reviewer-authored commits ignored": ("    if required in _commit_logins(commits, declared):", "    if False:"),
    "I2 committer identity ignored": ("            if login != \"web-flow\":", "            if False:"),
    "I3 unlinked commit authors accepted": (
        '        logins.add(_login(c.get("author"), f"commit {i} author (unlinked authors cannot be attributed)"))',
        '        logins.add(str((c.get("author") or {}).get("login")))'),
    "I4 empty commit list accepted": ("    if not isinstance(commits, list) or not commits:", "    if not isinstance(commits, list):"),
    "I5 audit does not read commits": ('        d = evaluate(pr, reviews, expected_head_sha=listed_sha, commits=gh.get_list(f"pulls/{number}/commits"))\n        open_results',
                                       '        d = evaluate(pr, reviews, expected_head_sha=listed_sha)\n        open_results'),
    # added after review of 77f2c30 (uooouy, 2026-12-19)
    "N2 merged audit does not read commits": (
        '        d = evaluate(pr, reviews, expected_head_sha=listed_sha, commits=gh.get_list(f"pulls/{number}/commits"))\n        merged_results',
        '        d = evaluate(pr, reviews, expected_head_sha=listed_sha, commits=[{"sha": "0" * 40, "author": pr["user"], "committer": None, "commit": {"message": ""}}] * pr["commits"])\n        merged_results'),
    "C1 commits optional again": ("expected_head_sha: str | None = None, *, commits: Any)",
                                  "expected_head_sha: str | None = None, *, commits: Any = None)"),
    "C2 partial commit list accepted": ("    if len(commits) != declared:", "    if False:"),
    "C3 API cap ignored": ("    if declared > COMMITS_API_CAP:", "    if False:"),
    "C4 declared count not validated": (
        "    if not isinstance(declared, int) or isinstance(declared, bool) or declared < 1:",
        "    if declared is None:"),
    "C5 co-author trailers ignored": ('        logins |= _co_author_logins(meta["message"])', "        pass"),
    "C6 co-author by name ignored": ("match.group(1) if match else None, name.strip().lower()",
                                     "match.group(1) if match else None,"),
    "C7 commit message not required": (
        '        if not isinstance(meta, dict) or not isinstance(meta.get("message"), str):\n            raise',
        '        if not isinstance(meta, dict) or not isinstance(meta.get("message"), str):\n            meta = {"message": ""}\n        if False:\n            raise'),
}
original = TOOL.read_text()
result = {"KILLED": 0, "SURVIVED": 0, "CRASH": 0, "TIMEOUT": 0}
try:
    for name, (old, new) in MUTANTS.items():
        assert original.count(old) == 1, name
        TOOL.write_text(original.replace(old, new, 1))
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                                "tests/test_cross_identity_review.py"], cwd=ROOT, capture_output=True, text=True,
                               timeout=300)
            outcome = {0: "SURVIVED", 1: "KILLED"}.get(r.returncode, "CRASH")
        except subprocess.TimeoutExpired:
            outcome = "TIMEOUT"
        result[outcome] += 1
        print(f"{outcome:8} {name}")
finally:
    TOOL.write_text(original)
print(f"{result['KILLED']}/{len(MUTANTS)} killed; survived {result['SURVIVED']}, crash {result['CRASH']}, "
      f"timeout {result['TIMEOUT']}")
sys.exit(0 if result["KILLED"] == len(MUTANTS) else 1)
