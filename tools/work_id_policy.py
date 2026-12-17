#!/usr/bin/env python3
"""UAO-P00-003: enforce the mandatory Work ID policy (governance/work_id_policy.yaml).

Commands
  check-registry  validate the roadmap IDs, the emergency exceptions and the record corrections (CI on every run)
  check-pr        reject a pull request without a valid Work ID or a registered, approved, unexpired exception
  report          compliance of historical PRs from a JSON list (gh pr list --json number,title,headRefName,state,author)

Exit status: 0 compliant, 1 violation, 2 usage or configuration error. Fails closed: a missing or malformed policy,
roadmap, exception or correction file is an error, never a pass.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "governance" / "work_id_policy.yaml"
EXCEPTIONS = ROOT / "governance" / "work_id_exceptions.yaml"
CORRECTIONS = ROOT / "governance" / "work_id_record_corrections.yaml"

FULL_ID = re.compile(r"\bUAO-P(\d{2})-(\d{3})\b")
BRANCH_ID = re.compile(r"(?:uao-)?p(\d{2})-(\d{3})(?![0-9])", re.IGNORECASE)
EXCEPTION_LINE = re.compile(r"^Work-ID-Exception:\s*(EX-\d{4}-\d{3})\s*$", re.MULTILINE)
REOPEN_LINE = re.compile(r"^Reopens-Work-ID:\s*(UAO-P\d{2}-\d{3})\s*:\s*\S", re.MULTILINE)


class PolicyError(Exception):
    """Configuration problem: the policy cannot be evaluated (exit 2)."""


def _yaml(path: Path, schema: str) -> dict[str, Any]:
    if not path.is_file():
        raise PolicyError(f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}: missing")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != schema:
        raise PolicyError(f"{path.name}: expected schema {schema}")
    return data


def load_roadmap(path: Path) -> dict[str, str]:
    """work_id -> status. Duplicate or malformed IDs are configuration errors."""
    if not path.is_file():
        raise PolicyError(f"roadmap {path} missing")
    statuses: dict[str, str] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            wid = (row.get("work_id") or "").strip()
            if not re.fullmatch(r"UAO-P\d{2}-\d{3}", wid):
                raise PolicyError(f"roadmap: malformed work_id {wid!r}")
            if wid in statuses:
                raise PolicyError(f"roadmap: duplicate work_id {wid}")
            statuses[wid] = (row.get("status") or "").strip()
    if not statuses:
        raise PolicyError("roadmap: no work items")
    return statuses


def _date(value: Any, field: str, ctx: str) -> dt.date:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError as exc:
        raise PolicyError(f"{ctx}: {field} is not an ISO date") from exc


def check_exceptions(exc_doc: dict[str, Any], policy: dict[str, Any], ids: dict[str, str],
                     today: dt.date) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Return (exceptions by id, violations). Expired unlinked exceptions are violations."""
    emergency = policy.get("emergency") or {}
    required = emergency.get("required_fields") or []
    days = int(emergency.get("link_deadline_days", 0))
    if days <= 0 or not required:
        raise PolicyError("policy: emergency.link_deadline_days and required_fields are mandatory")
    seen: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    entries = exc_doc.get("exceptions")
    if not isinstance(entries, list):
        raise PolicyError("exceptions: 'exceptions' must be a list")
    for e in entries:
        if not isinstance(e, dict):
            raise PolicyError(f"exceptions: entry {e!r} is not a mapping")
        if not isinstance(e.get("pr"), int) or isinstance(e.get("pr"), bool) or e["pr"] <= 0:
            raise PolicyError(f"exception {e.get('id', '?')}: pr must be a positive integer")
        eid = str(e.get("id", ""))
        ctx = f"exception {eid or '?'}"
        missing = [f for f in required if not str(e.get(f, "") or "").strip()]
        if missing:
            problems.append(f"{ctx}: missing {', '.join(missing)}")
            continue
        if not re.fullmatch(r"EX-\d{4}-\d{3}", eid):
            problems.append(f"{ctx}: id must look like EX-2026-001")
            continue
        if eid in seen:
            problems.append(f"{ctx}: duplicate id")
            continue
        approved = _date(e["approved_on"], "approved_on", ctx)
        deadline = _date(e["link_deadline"], "link_deadline", ctx)
        if approved > today:
            problems.append(f"{ctx}: approved_on {approved} is in the future")
        if deadline < approved or (deadline - approved).days > days:
            problems.append(f"{ctx}: link_deadline must be within {days} day(s) of approved_on")
        if _login(e["requested_by"]) == _login(e["approved_by"]):
            problems.append(f"{ctx}: the requester cannot approve their own exception")
        linked = str(e.get("linked_work_id", "") or "").strip()
        if linked and linked not in ids:
            problems.append(f"{ctx}: linked_work_id {linked} is not in the active roadmap")
        elif not linked and today > deadline:
            problems.append(f"{ctx}: link deadline {deadline} passed without linked_work_id")
        seen[eid] = e
    return seen, problems


def check_corrections(doc: dict[str, Any], ids: dict[str, str]) -> list[str]:
    problems: list[str] = []
    prs: set[int] = set()
    entries = doc.get("corrections")
    if not isinstance(entries, list):
        raise PolicyError("corrections: 'corrections' must be a list")
    for c in entries:
        if not isinstance(c, dict):
            raise PolicyError(f"corrections: entry {c!r} is not a mapping")
        pr = c.get("pr")
        if not isinstance(pr, int) or pr <= 0:
            problems.append(f"correction {pr!r}: pr must be a positive integer")
            continue
        if pr in prs:
            problems.append(f"correction PR #{pr}: duplicate")
        prs.add(pr)
        if c.get("work_id") not in ids:
            problems.append(f"correction PR #{pr}: work_id {c.get('work_id')!r} is not in the active roadmap")
        if not str(c.get("reason", "") or "").strip():
            problems.append(f"correction PR #{pr}: reason is required")
    return problems


def check_pr(title: str, branch: str, author: str, body: str, pr: int | None, policy: dict[str, Any],
             ids: dict[str, str], exceptions: dict[str, dict[str, Any]], today: dt.date) -> list[str]:
    for auto in policy.get("automated_authors") or []:
        if author == auto.get("author") and branch.startswith(str(auto.get("branch_prefix", "\0"))):
            if auto.get("work_id") not in ids:
                raise PolicyError(f"policy: automated author work_id {auto.get('work_id')} not in roadmap")
            return []
    title_ids = {f"UAO-P{a}-{b}" for a, b in FULL_ID.findall(title)}
    known = sorted(i for i in title_ids if i in ids)
    unknown = sorted(title_ids - set(known))
    m = EXCEPTION_LINE.findall(body or "")
    if not known:
        if m:
            return _check_exception_use(m, pr, author, exceptions, today)
        problems = ["PR title names no Work ID from the active roadmap (expected UAO-Pnn-nnn)"]
        problems += [f"{i} is not in the active roadmap" for i in unknown]
        return problems
    problems = [f"{i} is not in the active roadmap" for i in unknown]
    branch_ids = {f"UAO-P{a}-{b}" for a, b in BRANCH_ID.findall(branch)}
    if not branch_ids & set(known):
        problems.append(f"branch {branch!r} names none of {', '.join(known)} (use e.g. "
                        f"{known[0][4:].lower()}-short-name)")
    reopened = set(REOPEN_LINE.findall(body or ""))
    for i in known:
        if ids[i] == "DONE" and i not in reopened:
            problems.append(f"{i} is DONE; add 'Reopens-Work-ID: {i}: <reason>' to the PR body")
    return problems


def _check_exception_use(eids: list[str], pr: int | None, author: str, exceptions: dict[str, dict[str, Any]],
                         today: dt.date) -> list[str]:
    problems = []
    for eid in eids:
        e = exceptions.get(eid)
        if e is None:
            problems.append(f"{eid} is not a registered, valid exception in governance/work_id_exceptions.yaml")
            continue
        if pr is None or e["pr"] != pr:
            problems.append(f"{eid} is registered for PR #{e['pr']}, not this PR")
        if author and _login(e["approved_by"]) == _login(author):
            problems.append(f"{eid}: approved by the PR author")
        if today > _date(e["link_deadline"], "link_deadline", eid) and not e.get("linked_work_id"):
            problems.append(f"{eid}: link deadline passed")
    return problems


def _login(value: Any) -> str:
    """GitHub logins are case-insensitive: "Mallory" and "mallory" are the same account."""
    return str(value).strip().lstrip("@").casefold()


def report(prs: list[dict[str, Any]], ids: dict[str, str], corrections: dict[str, Any],
           policy: dict[str, Any]) -> dict[str, Any]:
    corrected = {c["pr"] for c in corrections.get("corrections") or []}
    rows = []
    for p in sorted(prs, key=lambda p: p["number"]):
        author = (p.get("author") or {}).get("login", "")
        author = "dependabot[bot]" if author == "app/dependabot" else author
        problems = check_pr(p["title"], p["headRefName"], author, "", p["number"], policy, ids, {},
                            dt.date.today())
        rows.append({"pr": p["number"], "state": p.get("state"), "compliant": not problems,
                     "corrected": p["number"] in corrected, "problems": problems})
    merged = [r for r in rows if r["state"] == "MERGED"]
    return {"prs": len(rows), "compliant": sum(r["compliant"] for r in rows),
            "merged": len(merged), "merged_compliant": sum(r["compliant"] for r in merged),
            "merged_noncompliant_uncorrected": [r["pr"] for r in merged if not r["compliant"] and not r["corrected"]],
            "rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--policy", type=Path, default=POLICY)
    ap.add_argument("--exceptions", type=Path, default=EXCEPTIONS)
    ap.add_argument("--corrections", type=Path, default=CORRECTIONS)
    ap.add_argument("--roadmap", type=Path)
    ap.add_argument("--today", type=dt.date.fromisoformat, default=dt.datetime.now(dt.timezone.utc).date())
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-registry")
    cp = sub.add_parser("check-pr")
    cp.add_argument("--title", default=os.environ.get("PR_TITLE", ""))
    cp.add_argument("--branch", default=os.environ.get("PR_BRANCH", ""))
    cp.add_argument("--author", default=os.environ.get("PR_AUTHOR", ""))
    cp.add_argument("--pr", type=int, default=int(os.environ["PR_NUMBER"]) if os.environ.get("PR_NUMBER") else None)
    cp.add_argument("--body-file", type=Path)
    rp = sub.add_parser("report")
    rp.add_argument("--prs", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        policy = _yaml(args.policy, "uao-work-id-policy/1")
        ids = load_roadmap(args.roadmap or ROOT / policy.get("roadmap", "roadmap/ROADMAP.active.csv"))
        exc_doc = _yaml(args.exceptions, "uao-work-id-exceptions/1")
        corr = _yaml(args.corrections, "uao-work-id-record-corrections/1")
        exceptions, problems = check_exceptions(exc_doc, policy, ids, args.today)
        problems += check_corrections(corr, ids)
        if args.cmd == "check-pr":
            body = args.body_file.read_text(encoding="utf-8") if args.body_file else os.environ.get("PR_BODY", "")
            if not args.title or not args.branch:
                raise PolicyError("check-pr needs --title and --branch (or PR_TITLE / PR_BRANCH)")
            problems += check_pr(args.title, args.branch, args.author, body, args.pr, policy, ids, exceptions,
                                 args.today)
        elif args.cmd == "report":
            print(json.dumps(report(json.loads(args.prs.read_text(encoding="utf-8")), ids, corr, policy), indent=2))
            return 0
    except PolicyError as exc:
        print(f"work-id policy: configuration error: {exc}", file=sys.stderr)
        return 2
    for p in problems:
        print(f"work-id policy: {p}", file=sys.stderr)
    if not problems:
        print(f"work-id policy: OK ({args.cmd}, {len(ids)} work items)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
