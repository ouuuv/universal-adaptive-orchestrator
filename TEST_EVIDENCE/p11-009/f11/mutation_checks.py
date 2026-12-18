#!/usr/bin/env python3
"""F11 mutation checks: each mutant weakens one part of the structured rubric criteria in src/uao/evaluation.py
and must make at least one F11 test fail. Run from the repository root; the source file is restored after each."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path("src/uao/evaluation.py")
MUTANTS = [
    ("set_equals accepts extra items", "            return False, f\"unexpected item {x!r}\"",
     "            continue"),
    ("set_equals ignores missing items", "    return not remaining, f\"missing={remaining}\"",
     "    return True, f\"missing={remaining}\""),
    ("set_equals compares loosely (==)", "            if strict_equal(x, y):", "            if x == y:"),
    ("set_equals skips items without the projected key",
     "        if not all(isinstance(x, dict) and proj in x for x in got):",
     "        got = [x for x in got if isinstance(x, dict) and proj in x]\n        if False:"),
    ("length always true", "        return len(got) == int(c[\"value\"]), f\"length={len(got)}\"",
     "        return True, f\"length={len(got)}\""),
    ("length accepts any type", "        if not isinstance(got, (list, dict)):", "        if got is None:"),
    # the pre-F11 behaviour in full: no guard, substring search in the JSON dump
    ("text kinds match the JSON dump again", [
        ("    if kind in TEXT_KINDS and not isinstance(got, str):", "    if False:"),
        ("    text = got\n", "    text = got if isinstance(got, str) else json.dumps(got, sort_keys=True)\n")]),
    ("text kinds on structures pass silently", "        return False, (f\"{kind} applies to text only",
     "        return True, (f\"{kind} applies to text only"),
    ("structured not_contains skips nested values", "        return [k for k in value if isinstance(k, str)] + [s for v in value.values() for s in _string_leaves(v)]",
     "        return [k for k in value if isinstance(k, str)]"),
    ("structured not_contains skips non-string scalars", "        return [json.dumps(value)]  # scalars", "        return []  # scalars"),
    ("set_equals compares numbers loosely", "            if strict_equal(x, y):", "            if strict_equal(x, y, numeric=\"loose\"):"),
    ("structured not_contains ignores keys", "        return [k for k in value if isinstance(k, str)] + [s for v in value.values() for s in _string_leaves(v)]",
     "        return [s for v in value.values() for s in _string_leaves(v)]"),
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
