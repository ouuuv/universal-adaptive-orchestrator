#!/usr/bin/env python3
"""UAO-P00-002 owner-decision register: each mutant removes one rule from tools/owner_decisions.py and must make
tests/test_owner_decisions_register.py fail. Run from the repository root; the file is restored after each."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path("tools/owner_decisions.py")
MUTANTS = [
    ("self-approval allowed", "if not _acct(by) or _is_implementer(by):", "if not _acct(by):"),
    ("missing decider allowed (#57 reviewer mutant)", "if not _acct(by) or _is_implementer(by):",
     "if _is_implementer(by):"),
    ("any account may decide", "elif _acct(by) != _acct(owner):", "elif False:"),
    ("OD-01 owner mismatch allowed", "if by and owner and _acct(by) != _acct(owner):", "if False:"),
    ("dependencies ignored", 'if by_id.get(dep, {}).get("status") != "DECIDED":', "if False:"),
    ("record file not required", "if target is None or not target.is_relative_to(base) or not target.is_file():",
     "if target is None:"),
    ("record may live anywhere / traversal", "not target.is_relative_to(base) or not target.is_file()",
     "not target.is_file()"),
    ("record need not name the decision", 'if not re.search(rf"\\b{re.escape(did)}\\b", text) or not by or by not in text:',
     "if False:"),
    ("evidence_url not required", "if not m:", "if False:"),
    ("review state ignored", 'if rv["state"] != "APPROVED":', "if False:"),
    ("review author ignored", 'if _acct(rv["reviewer"]) != _acct(by):', "if False:"),
    ("self-review allowed", 'if _acct(rv["reviewer"]) == _acct(rv["pr_author"]):', "if False:"),
    ("fetch failure ignored", "out.append(f\"{d['id']}: review could not be fetched ({exc.__class__.__name__})\")", "pass"),
    ("implementing accounts not pinned",
     "if not isinstance(declared, list) or {_acct(a) for a in declared} != IMPLEMENTING_ACCOUNTS \\\n"
     "            or len(declared) != len(IMPLEMENTING_ACCOUNTS):", "if False:"),
    ("owner may be an implementer", "if owner and _is_implementer(owner):", "if False:"),
    # #57 review 6414257538: xuuux-voox is an implementing account too, and logins are case-insensitive
    ("only uooouy pinned as implementer (#57 HIGH)", 'IMPLEMENTING_ACCOUNTS = frozenset({"uooouy", "xuuux-voox"})',
     'IMPLEMENTING_ACCOUNTS = frozenset({"uooouy"})'),
    ("implementer may write the proving review", 'if _is_implementer(rv["reviewer"]):', "if False:"),
    ("duplicate implementing accounts accepted", "or len(declared) != len(IMPLEMENTING_ACCOUNTS):", "or False:"),
    ("logins compared case-sensitively", "return value.strip().lower() if isinstance(value, str)",
     "return value.strip() if isinstance(value, str)"),
    ("owner set without OD-01", 'if owner and od01.get("status") != "DECIDED":', "if False:"),
    ("matrix approval unchecked", 'if matrix.get("status") != "DRAFT_AWAITING_OWNER_APPROVAL" and', "if False and"),
    ("any status accepted", 'if d["status"] not in ("OPEN", "DECIDED"):', "if False:"),
    ("unknown Work IDs accepted", "if wid not in ROADMAP_IDS:", "if False:"),
    ("blocks ignored (#57 reviewer mutant)", 'd.get("depends_on", []) + d.get("blocks", [])', 'd.get("depends_on", [])'),
    ("CLI always exits 0 (#57 reviewer mutant)", "return 1 if found else 0", "return 0"),
]
TESTS = ["tests/test_owner_decisions_register.py", "-q", "-x", "-p", "no:cacheprovider"]


def main() -> int:
    original = SRC.read_text(encoding="utf-8")
    survived = crashed = 0
    try:
        for name, old, new in MUTANTS:
            assert original.count(old) == 1, f"anchor not unique for {name!r}: {old!r}"
            SRC.write_text(original.replace(old, new, 1), encoding="utf-8")
            rc = subprocess.run([sys.executable, "-m", "pytest", *TESTS], capture_output=True).returncode
            # only pytest exit 1 (tests ran and failed) is a kill; 2-5 mean the mutant broke collection or usage
            survived += rc == 0
            crashed += rc not in (0, 1)
            print(f"{ {0: 'SURVIVED', 1: 'KILLED  '}.get(rc, 'CRASH   ') } rc={rc} {name}", flush=True)
    finally:
        SRC.write_text(original, encoding="utf-8")
    print(f"{len(MUTANTS) - survived - crashed}/{len(MUTANTS)} killed; survived {survived}, crash {crashed}")
    return 1 if survived or crashed else 0


if __name__ == "__main__":
    sys.exit(main())
