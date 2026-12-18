#!/usr/bin/env python3
"""UAO-P00-002: check governance/owner_decisions_required.yaml.

Offline (`check`) this is a CONSISTENCY check only. A DECIDED entry needs a record file inside roadmap/decisions/ that
names the decision id and the deciding account, plus an `evidence_url` to an APPROVED GitHub pull-request review. The
deciding account must be the confirmed owner and never the implementing account (pinned below). The responsibility
matrix may not leave DRAFT without a DECIDED OD-02. `decided_by_account` is self-declared text, so offline the check
cannot prove who decided.

`check --online` adds the binding: for every DECIDED entry it fetches the review named by `evidence_url` through the
GitHub API (`gh api`) and requires state APPROVED, a review author equal to `decided_by_account`, and a review author
other than the PR author. Until an online check has passed, a DECIDED entry is a claim, not a proven owner decision.

Usage: python3 tools/owner_decisions.py check [--online] [--register PATH] [--matrix PATH]
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "governance" / "owner_decisions_required.yaml"
MATRIX = ROOT / "governance" / "responsibility_matrix.yaml"
REPO = "ouuuv/universal-adaptive-orchestrator"
# Pinned: changing the implementing account must change this line too, so the change is visible in review.
IMPLEMENTING_ACCOUNT = "uooouy"
EVIDENCE_URL = re.compile(rf"^https://github\.com/{re.escape(REPO)}/pull/(\d+)#pullrequestreview-(\d+)$")
ROADMAP_IDS = set(re.findall(r"^(UAO-P\d\d-\d{3}),", (ROOT / "roadmap" / "ROADMAP.active.csv").read_text("utf-8"),
                             re.M))

# fetch_review(pr_number, review_id) -> {"state": str, "reviewer": str, "pr_author": str}
Fetcher = Callable[[int, int], dict]


def gh_fetch_review(pr: int, review: int) -> dict:
    def api(path: str) -> dict:
        out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True).stdout
        return json.loads(out)
    r = api(f"repos/{REPO}/pulls/{pr}/reviews/{review}")
    p = api(f"repos/{REPO}/pulls/{pr}")
    return {"state": r["state"], "reviewer": r["user"]["login"], "pr_author": p["user"]["login"]}


def _record_problems(did: str, rec: dict, root: Path) -> list[str]:
    out: list[str] = []
    path = rec.get("path")
    base = (root / "roadmap" / "decisions").resolve()
    target = (root / path).resolve() if isinstance(path, str) and path else None
    if target is None or not target.is_relative_to(base) or not target.is_file():
        return [f"{did}: DECIDED without a record file in roadmap/decisions/"]
    text = target.read_text("utf-8")
    by = rec.get("decided_by_account")
    if not re.search(rf"\b{re.escape(did)}\b", text) or not by or by not in text:
        out.append(f"{did}: record file does not name {did} and the deciding account")
    return out


def problems(reg: dict, matrix: dict, root: Path = ROOT, fetch_review: Fetcher | None = None) -> list[str]:
    out: list[str] = []
    if reg.get("implementing_account") != IMPLEMENTING_ACCOUNT:
        out.append(f"implementing_account must be {IMPLEMENTING_ACCOUNT!r} (pinned in tools/owner_decisions.py)")
    ids = [d["id"] for d in reg["decisions"]]
    if len(ids) != len(set(ids)):
        out.append("duplicate decision id")
    by_id = {d["id"]: d for d in reg["decisions"]}
    owner = reg.get("confirmed_owner_account")
    od01 = by_id.get("OD-01", {})
    if owner and od01.get("status") != "DECIDED":
        out.append("confirmed_owner_account set without a DECIDED OD-01")
    if owner and owner == IMPLEMENTING_ACCOUNT:
        out.append("confirmed_owner_account equals the implementing account")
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
            out += _record_problems(d["id"], rec, root)
            by = rec.get("decided_by_account")
            if not by or by == IMPLEMENTING_ACCOUNT:
                out.append(f"{d['id']}: decided by the implementing account or by nobody")
            if d["id"] == "OD-01":
                if by and owner and by != owner:
                    out.append(f"OD-01: decided by {by!r}, but confirmed_owner_account is {owner!r}")
            elif by != owner:
                out.append(f"{d['id']}: decided by {by!r}, not by the confirmed owner account {owner!r}")
            m = EVIDENCE_URL.match(rec.get("evidence_url") or "")
            if not m:
                out.append(f"{d['id']}: evidence_url is not a pull-request review URL of {REPO}")
            elif fetch_review is not None:
                try:
                    rv = fetch_review(int(m.group(1)), int(m.group(2)))
                except Exception as exc:  # noqa: BLE001 - any failure to fetch is a failure to prove
                    out.append(f"{d['id']}: review could not be fetched ({exc.__class__.__name__})")
                else:
                    if rv["state"] != "APPROVED":
                        out.append(f"{d['id']}: review state is {rv['state']}, not APPROVED")
                    if rv["reviewer"] != by:
                        out.append(f"{d['id']}: review author {rv['reviewer']!r} is not {by!r}")
                    if rv["reviewer"] == rv["pr_author"] or rv["reviewer"] == IMPLEMENTING_ACCOUNT:
                        out.append(f"{d['id']}: review is a self-review")
            for dep in d.get("depends_on", []):
                if by_id.get(dep, {}).get("status") != "DECIDED":
                    out.append(f"{d['id']}: DECIDED before its dependency {dep}")
    if matrix.get("status") != "DRAFT_AWAITING_OWNER_APPROVAL" and by_id.get("OD-02", {}).get("status") != "DECIDED":
        out.append("responsibility matrix marked approved without a DECIDED OD-02")
    return out


def main(argv: list[str]) -> int:
    args = argv[1:]
    if not args or args[0] != "check":
        print(__doc__, file=sys.stderr)
        return 2
    online, register, matrix = False, REGISTER, MATRIX
    rest = args[1:]
    while rest:
        flag = rest.pop(0)
        if flag == "--online":
            online = True
        elif flag in ("--register", "--matrix") and rest:
            value = Path(rest.pop(0))
            register, matrix = (value, matrix) if flag == "--register" else (register, value)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    reg = yaml.safe_load(register.read_text("utf-8"))
    found = problems(reg, yaml.safe_load(matrix.read_text("utf-8")),
                     fetch_review=gh_fetch_review if online else None)
    for p in found:
        print(f"owner-decisions: {p}", file=sys.stderr)
    open_ids = [d["id"] for d in reg["decisions"] if d["status"] == "OPEN"]
    decided = [d["id"] for d in reg["decisions"] if d["status"] == "DECIDED"]
    mode = "online (review binding verified)" if online else "offline (consistency only)"
    print(f"owner-decisions: {'FAIL' if found else 'ok'} [{mode}]; open: {', '.join(open_ids) or 'none'}"
          + (f"; decided: {', '.join(decided)}" if decided else ""))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
