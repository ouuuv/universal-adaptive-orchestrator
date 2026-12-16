#!/usr/bin/env python3
"""Build roadmap/ROADMAP.active.csv from the immutable baseline + change set.

Usage: python3 tools/build_active_roadmap.py [--check]

* Reads roadmap/ROADMAP.csv (baseline, never modified) and
  roadmap/active_changes.yaml (corrections, additions, status updates).
* Writes roadmap/ROADMAP.active.csv. With --check, only verifies that the
  committed active file is up to date (used by CI) and exits 1 otherwise.
* Fails if a Work ID would be duplicated or reused, if a dependency is unknown,
  or if the active hard-dependency graph still contains a cycle.
* Cascade exceptions (CR-0006, owner decision D-5): a DONE item whose hard
  dependency chain reaches a non-DONE item through DONE items only must be
  listed in ``cascade_exceptions`` with exactly that set of open upstream items
  (computed here, never trusted from the file). A missing, stale or inexact
  exception fails the build, so the open dependencies and the production gate
  of every such item stay explicit in ``blocked_by``.
* ``gate`` on a dependency correction (soft dependency) is copied to
  ``blocked_by`` as a production-readiness gate.
"""
from __future__ import annotations

import csv
import io
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from roadmap_audit import ID_RE, parse_deps, tarjan  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "roadmap" / "ROADMAP.csv"
CHANGES = ROOT / "roadmap" / "active_changes.yaml"
ACTIVE = ROOT / "roadmap" / "ROADMAP.active.csv"

COLUMNS = [
    "work_id", "phase", "phase_name", "title", "acceptance_criterion",
    "dependencies_baseline", "dependencies_active", "soft_dependencies",
    "suggested_owner_role", "priority", "status", "percent_complete",
    "evidence", "blocked_by", "updated_at", "origin", "change_refs",
]


def build() -> str:
    text = BASELINE.read_bytes().decode("utf-8-sig")
    base_rows = list(csv.DictReader(text.splitlines()))
    changes = yaml.safe_load(CHANGES.read_text(encoding="utf-8"))
    phase_names = {r["phase"]: r["phase_name"] for r in base_rows}

    rows: dict[str, dict] = {}
    for r in base_rows:
        deps = parse_deps(r["dependencies"])
        rows[r["work_id"]] = {
            "work_id": r["work_id"], "phase": r["phase"], "phase_name": r["phase_name"],
            "title": r["title"], "acceptance_criterion": r["acceptance_criterion"],
            "dependencies_baseline": ";".join(deps), "dependencies_active": list(deps),
            "soft_dependencies": [], "suggested_owner_role": r["suggested_owner_role"],
            "priority": r["priority"], "status": r["status"],
            "percent_complete": r["percent_complete"], "evidence": r["evidence"],
            "blocked_by": r["blocked_by"], "updated_at": r["updated_at"],
            "origin": "baseline-v0.1.0", "change_refs": [],
        }

    for add in changes.get("additions", []):
        wid = add["work_id"]
        if not ID_RE.match(wid):
            raise SystemExit(f"malformed Work ID {wid}")
        if wid in rows:
            raise SystemExit(f"Work ID reuse forbidden: {wid}")
        rows[wid] = {
            "work_id": wid, "phase": add["phase"], "phase_name": phase_names[add["phase"]],
            "title": add["title"], "acceptance_criterion": add["acceptance"],
            "dependencies_baseline": "", "dependencies_active": list(add.get("dependencies", [])),
            "soft_dependencies": [], "suggested_owner_role": add["owner"],
            "priority": add["priority"], "status": "NOT_STARTED", "percent_complete": "0",
            "evidence": "", "blocked_by": "", "updated_at": "",
            "origin": f"active-changes-{changes['change_set_version']}", "change_refs": ["ADD"],
        }

    gates: dict[str, list[str]] = {}
    for cor in changes.get("dependency_corrections", []):
        row = rows[cor["work_id"]]
        dep = cor["demote_dependency"]
        if dep not in row["dependencies_active"]:
            raise SystemExit(f"{cor['change_id']}: {dep} not a dependency of {cor['work_id']}")
        row["dependencies_active"].remove(dep)
        row["soft_dependencies"].append(dep)
        row["change_refs"].append(cor["change_id"])
        if cor.get("gate"):
            gates.setdefault(cor["work_id"], []).append(f"{cor['change_id']} gate: {cor['gate']}")

    for upd in changes.get("status_updates", []) or []:
        row = rows[upd["work_id"]]
        row["status"] = upd["status"]
        row["percent_complete"] = str(upd.get("percent_complete", row["percent_complete"]))
        row["evidence"] = " | ".join(upd.get("evidence", []))
        row["updated_at"] = upd.get("updated_at", "")
        if upd.get("blocked_by"):
            row["blocked_by"] = " | ".join(upd["blocked_by"])
        row["change_refs"].append(upd.get("change_id", "STATUS"))
    check_done_updates(changes.get("status_updates", []) or [], ROOT)

    known = set(rows)
    for wid, row in rows.items():
        for d in row["dependencies_active"] + row["soft_dependencies"]:
            if d not in known:
                raise SystemExit(f"{wid}: unknown dependency {d}")
    cycles = tarjan({k: v["dependencies_active"] for k, v in rows.items()})
    if cycles:
        raise SystemExit(f"active graph still has cycles: {cycles}")

    apply_cascade_exceptions(rows, changes.get("cascade_exceptions") or [], gates)
    for wid, texts in gates.items():
        rows[wid]["blocked_by"] = " | ".join(filter(None, [rows[wid]["blocked_by"], *texts]))

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for wid in sorted(rows):
        row = dict(rows[wid])
        for key in ("dependencies_active", "soft_dependencies", "change_refs"):
            row[key] = ";".join(row[key])
        writer.writerow(row)
    return buf.getvalue()


_PATH = re.compile(r"^[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)+/?$")


def check_done_updates(updates: list[dict], root: Path) -> None:
    """A DONE update needs percent_complete 100, at least one evidence entry, and every evidence entry
    that starts with a repository path must point to an existing file or directory (owner directive
    2026-12-17: no Work ID is closed without evidence)."""
    problems = []
    for upd in updates:
        if upd.get("status") != "DONE":
            continue
        wid = upd["work_id"]
        if int(upd.get("percent_complete", 0)) != 100:
            problems.append(f"{wid}: DONE requires percent_complete 100, got {upd.get('percent_complete')}")
        evidence = upd.get("evidence") or []
        if not evidence:
            problems.append(f"{wid}: DONE without evidence")
        for item in evidence:
            head = str(item).strip().split()[0].strip("`'\"").split("::")[0] if str(item).strip() else ""
            if _PATH.match(head) and not (root / head).exists():
                problems.append(f"{wid}: evidence path does not exist: {head}")
    if problems:
        raise SystemExit("DONE status updates without valid evidence:\n  " + "\n  ".join(problems))


def open_upstream(rows: dict[str, dict], wid: str) -> set[str]:
    """Non-DONE items reachable from ``wid`` over hard dependencies whose path runs through DONE items only."""
    found: set[str] = set()
    seen: set[str] = set()
    stack = list(rows[wid]["dependencies_active"])
    while stack:
        dep = stack.pop()
        if dep in seen:
            continue
        seen.add(dep)
        if rows[dep]["status"] == "DONE":
            stack.extend(rows[dep]["dependencies_active"])
        else:
            found.add(dep)
    return found


def apply_cascade_exceptions(rows: dict[str, dict], exceptions: list[dict], gates: dict[str, list[str]]) -> None:
    needed = {wid: open_upstream(rows, wid) for wid, row in rows.items() if row["status"] == "DONE"}
    needed = {wid: deps for wid, deps in needed.items() if deps}
    listed: dict[str, tuple[dict, dict]] = {}
    for exc in exceptions:
        for item in exc.get("items", []):
            if item["work_id"] in listed:
                raise SystemExit(f"cascade exception listed twice: {item['work_id']}")
            listed[item["work_id"]] = (exc, item)
    problems = []
    for wid in sorted(set(needed) - set(listed)):
        problems.append(f"{wid} is DONE with open hard upstream {sorted(needed[wid])} but has no cascade exception")
    for wid in sorted(set(listed) - set(needed)):
        problems.append(f"stale cascade exception: {wid} has no open hard upstream (or is not DONE)")
    for wid in sorted(set(listed) & set(needed)):
        declared = set(listed[wid][1].get("open_upstream", []))
        if declared != needed[wid]:
            problems.append(f"{wid}: open_upstream {sorted(declared)} != computed {sorted(needed[wid])}")
    if problems:
        raise SystemExit("cascade exceptions out of date:\n  " + "\n  ".join(problems))
    for wid, (exc, item) in listed.items():
        text = (f"{exc['change_id']} temporary exception ({exc['decision']}): DONE kept while hard upstream "
                f"{'/'.join(sorted(needed[wid]))} is open; {exc['production_gate']}")
        if item.get("gate"):
            text += f"; {item['gate']}"
        text += f"; recompute after {exc['review_after']}"
        gates.setdefault(wid, []).insert(0, text)
        rows[wid]["change_refs"].append(exc["change_id"])


def main(argv: list[str]) -> int:
    content = build()
    if "--check" in argv:
        current = ACTIVE.read_text(encoding="utf-8") if ACTIVE.exists() else ""
        if current != content:
            print("roadmap/ROADMAP.active.csv is out of date; run tools/build_active_roadmap.py")
            return 1
        print("active roadmap up to date")
        return 0
    ACTIVE.write_text(content, encoding="utf-8")
    print(f"wrote {ACTIVE.relative_to(ROOT)} ({content.count(chr(10)) - 1} items)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
