#!/usr/bin/env python3
"""F13-F15 mutation checks: each mutant undoes or weakens one part of the F13, F14 or F15 fix in
src/uao/evaluation.py and must make at least one test fail. Run from the repository root; the source file is restored after each."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path("src/uao/evaluation.py")
MUTANTS = [
    ("F13 weighted threshold ignored", "    if \"min_weighted_score\" in acceptance and m[\"weighted_score\"] < float(acceptance[\"min_weighted_score\"]):",
     "    if False:"),
    ("F13 weighted boundary made exclusive", "m[\"weighted_score\"] < float(acceptance[\"min_weighted_score\"])",
     "m[\"weighted_score\"] <= float(acceptance[\"min_weighted_score\"])"),
    ("F13 weighted threshold always applied (default 1.0)",
     "    if \"min_weighted_score\" in acceptance and m[\"weighted_score\"] < float(acceptance[\"min_weighted_score\"]):",
     "    if m[\"weighted_score\"] < float(acceptance.get(\"min_weighted_score\", 1.0)):"),
    ("F14 approval request counted as UNKNOWN again", "cat = \"NEEDS_APPROVAL\" if a[\"status\"] == \"needs_approval\" else",
     "cat = \"UNKNOWN\" if a[\"status\"] == \"needs_approval\" else"),
    ("F15 old misleading names", "\"any_pass\": ok_n > 0, \"majority_pass\": majority_pass(ok_n, runs),",
     "\"pass_at_k\": ok_n > 0, \"majority\": majority_pass(ok_n, runs),"),
    ("F15 majority_pass counts a tie", "    return passes * 2 > runs", "    return passes * 2 >= runs"),
]
TESTS = ["tests/test_evaluation_review_fixes.py", "tests/test_evaluation_scope.py", "-q", "-x", "-p", "no:cacheprovider"]


def main() -> int:
    original = SRC.read_text(encoding="utf-8")
    survived = 0
    try:
        for name, *edit in MUTANTS:
            pairs = edit[0] if len(edit) == 1 else [tuple(edit)]
            mutated = original
            for old, new in pairs:
                assert mutated.count(old) == 1, f"anchor not unique for {name!r}: {old!r}"
                mutated = mutated.replace(old, new, 1)
            SRC.write_text(mutated, encoding="utf-8")
            rc = subprocess.run([sys.executable, "-m", "pytest", *TESTS], capture_output=True).returncode
            killed = rc != 0
            survived += not killed
            print(f"{'KILLED  ' if killed else 'SURVIVED'} rc={rc} {name}")
    finally:
        SRC.write_text(original, encoding="utf-8")
    print(f"{len(MUTANTS) - survived}/{len(MUTANTS)} killed")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
