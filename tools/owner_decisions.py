#!/usr/bin/env python3
"""UAO-P00-002: check governance/owner_decisions_required.yaml.

No decision may be DECIDED without a record in roadmap/decisions/ made by the confirmed owner account, never by the
implementing account; the responsibility matrix may not leave DRAFT without a DECIDED OD-02.
Usage: python3 tools/owner_decisions.py check
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "governance" / "owner_decisions_required.yaml"
MATRIX = ROOT / "governance" / "responsibility_matrix.yaml"
ROADMAP_IDS = set(re.findall(r"^(UAO-P\d\d-\d{3}),", (ROOT / "roadmap" / "ROADMAP.active.csv").read_text("utf-8"),
                             re.M))


def problems(reg: dict, matrix: dict, root: Path = ROOT) -> list[str]:
    out: list[str] = []
    ids = [d["id"] for d in reg["decisions"]]
    if len(ids) != len(set(ids)):
        out.append("duplicate decision id")
    by_id = {d["id"]: d for d in reg["decisions"]}
    owner = reg.get("confirmed_owner_account")
    od01 = by_id.get("OD-01", {})
    if owner and od01.get("status") != "DECIDED":
        out.append("confirmed_owner_account set without a DECIDED OD-01")
    for d in reg["decisions"]:
        if d["status"] not in ("OPEN", "DECIDED"):
            out.append(f"{d['id']}: unknown status {d['status']}")
        for wid in d["work_ids"]:
            if wid not in ROADMAP_IDS:
                out.append(f"{d['id']}: {wid} is not in roadmap/ROADMAP.active.csv")
        for dep in d.get("depends_on", []) + d.get("blocks", []):
            if dep not in by_id:
                out.append(f"{d['id']}: unknown reference {dep}")
        if d["status"] == "DECIDED":
            rec = d.get("record") or {}
            path = rec.get("path")
            if not path or not path.startswith("roadmap/decisions/") or not (root / path).is_file():
                out.append(f"{d['id']}: DECIDED without a record file in roadmap/decisions/")
            by = rec.get("decided_by_account")
            if not by or by == reg["implementing_account"]:
                out.append(f"{d['id']}: decided by the implementing account or by nobody")
            if d["id"] != "OD-01" and by != owner:
                out.append(f"{d['id']}: decided by {by!r}, not by the confirmed owner account {owner!r}")
            for dep in d.get("depends_on", []):
                if by_id[dep]["status"] != "DECIDED":
                    out.append(f"{d['id']}: DECIDED before its dependency {dep}")
    if matrix.get("status") != "DRAFT_AWAITING_OWNER_APPROVAL" and by_id.get("OD-02", {}).get("status") != "DECIDED":
        out.append("responsibility matrix marked approved without a DECIDED OD-02")
    return out


def main(argv: list[str]) -> int:
    if argv[1:] != ["check"]:
        print(__doc__, file=sys.stderr)
        return 2
    found = problems(yaml.safe_load(REGISTER.read_text("utf-8")), yaml.safe_load(MATRIX.read_text("utf-8")))
    for p in found:
        print(f"owner-decisions: {p}", file=sys.stderr)
    open_ids = [d["id"] for d in yaml.safe_load(REGISTER.read_text("utf-8"))["decisions"] if d["status"] == "OPEN"]
    print(f"owner-decisions: {'FAIL' if found else 'ok'}; open: {', '.join(open_ids) or 'none'}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
