#!/usr/bin/env python3
"""F17 mutation checks: each mutant undoes or weakens one part of the F17 case-scoped label key in
src/uao/evaluation.py and must make at least one test fail. Run from the repository root; the source file is restored after each."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path("src/uao/evaluation.py")
MUTANTS = [
    ("F17 case scope ignored (key is output only)",
     "        if check.get(\"label_scope\", \"case\") == \"case\":",
     "        if False:"),
    ("F17 default scope flipped to output",
     "        if check.get(\"label_scope\", \"case\") == \"case\":",
     "        if check.get(\"label_scope\", \"output\") == \"case\":"),
    ("F17 case id dropped from the lookup key",
     "        key = (check[\"criterion\"], digest, where.get(\"case_id\"), where.get(\"input_sha256\"))",
     "        key = (check[\"criterion\"], digest, None, where.get(\"input_sha256\"))"),
    ("F17 input hash dropped from the lookup key",
     "        key = (check[\"criterion\"], digest, where.get(\"case_id\"), where.get(\"input_sha256\"))",
     "        key = (check[\"criterion\"], digest, where.get(\"case_id\"), None)"),
    ("F17 loader keys by output only",
     "        key = (lab[\"criterion\"], lab[\"output_sha256\"], lab.get(\"case_id\") or None, lab.get(\"input_sha256\") or None)",
     "        key = (lab[\"criterion\"], lab[\"output_sha256\"], None, None)"),
    ("F17 half-key entries accepted",
     "        if bool(lab.get(\"case_id\")) != bool(lab.get(\"input_sha256\")):",
     "        if False:"),
    ("F17 pending report omits the case key",
     "                {\"pending\": True, \"criterion\": check[\"criterion\"], \"output_sha256\": digest, **where}",
     "                {\"pending\": True, \"criterion\": check[\"criterion\"], \"output_sha256\": digest}"),
    ("F17 input hash taken from a constant",
     "        case_ctx = {\"case_id\": case[\"id\"], \"input_sha256\": sha256_of(case.get(\"input\", {}))}",
     "        case_ctx = {\"case_id\": case[\"id\"], \"input_sha256\": sha256_of({})}"),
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
