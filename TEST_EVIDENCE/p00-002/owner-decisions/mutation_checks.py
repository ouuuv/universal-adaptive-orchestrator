#!/usr/bin/env python3
"""UAO-P00-002 owner-decision register: each mutant removes one rule from tools/owner_decisions.py and must make
tests/test_owner_decisions_register.py fail. Run from the repository root; the file is restored after each."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path("tools/owner_decisions.py")
MUTANTS = [
    ("self-approval allowed", "if not by or by == IMPLEMENTING_ACCOUNT:", "if not by:"),
    ("missing decider allowed (#57 reviewer mutant)", "if not by or by == IMPLEMENTING_ACCOUNT:",
     "if by == IMPLEMENTING_ACCOUNT:"),
    ("any account may decide", "elif by != owner:", "elif False:"),
    ("OD-01 owner mismatch allowed", "if by and owner and by != owner:", "if False:"),
    ("dependencies ignored", 'if by_id.get(dep, {}).get("status") != "DECIDED":', "if False:"),
    ("record file not required", "if target is None or not target.is_relative_to(base) or not target.is_file():",
     "if target is None:"),
    ("record may live anywhere / traversal", "not target.is_relative_to(base) or not target.is_file()",
     "not target.is_file()"),
    ("record need not name the decision", 'if not re.search(rf"\\b{re.escape(did)}\\b", text) or not by or by not in text:',
     "if False:"),
    ("evidence_url not required", "if not m:", "if False:"),
    ("review state ignored", 'if rv["state"] != "APPROVED":', "if False:"),
    ("review author ignored", 'if rv["reviewer"] != by:', "if False:"),
    ("self-review allowed", 'if rv["reviewer"] == rv["pr_author"] or rv["reviewer"] == IMPLEMENTING_ACCOUNT:', "if False:"),
    ("fetch failure ignored", "out.append(f\"{d['id']}: review could not be fetched ({exc.__class__.__name__})\")", "pass"),
    ("implementing account not pinned", 'if reg.get("implementing_account") != IMPLEMENTING_ACCOUNT:', "if False:"),
    ("owner may be the implementer", "if owner and owner == IMPLEMENTING_ACCOUNT:", "if False:"),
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
    survived = 0
    try:
        for name, old, new in MUTANTS:
            assert original.count(old) == 1, f"anchor not unique for {name!r}: {old!r}"
            SRC.write_text(original.replace(old, new, 1), encoding="utf-8")
            rc = subprocess.run([sys.executable, "-m", "pytest", *TESTS], capture_output=True).returncode
            survived += rc == 0
            print(f"{'KILLED  ' if rc else 'SURVIVED'} rc={rc} {name}", flush=True)
    finally:
        SRC.write_text(original, encoding="utf-8")
    print(f"{len(MUTANTS) - survived}/{len(MUTANTS)} killed")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
