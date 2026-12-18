#!/usr/bin/env python3
"""F16 mutation checks: each mutant undoes or weakens one part of the F16 sampling gate in
src/uao/evaluation.py and must make at least one test fail. Run from the repository root; the source file is restored after each."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path("src/uao/evaluation.py")
MUTANTS = [
    ("F16 Wilson gate ignored", "        wilson_ok = lower >= float(sampling.get(\"min_wilson_lower_95\", 0.0))",
     "        wilson_ok = True"),
    ("F16 Wilson bound made exclusive", "        wilson_ok = lower >= float(sampling.get(\"min_wilson_lower_95\", 0.0))",
     "        wilson_ok = lower > float(sampling.get(\"min_wilson_lower_95\", 0.0))"),
    ("F16 Wilson gate replaces the pass fraction", "\"passed\": frac >= float(sampling[\"min_pass_fraction\"]) and wilson_ok",
     "\"passed\": wilson_ok"),
    ("F16 gate reported but not stored", "                                 \"min_wilson_lower_95\": sampling.get(\"min_wilson_lower_95\"),\n",
     ""),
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
