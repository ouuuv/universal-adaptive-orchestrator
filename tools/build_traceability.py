#!/usr/bin/env python3
"""Generate REQUIREMENTS_TRACEABILITY.csv from roadmap/traceability.yaml.

Usage: python3 tools/build_traceability.py [--check]
--check fails if the CSV is stale or if any listed implementation/test path
or Work ID does not exist (so the matrix cannot reference phantom evidence).
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "roadmap" / "traceability.yaml"
OUT = ROOT / "REQUIREMENTS_TRACEABILITY.csv"
ACTIVE = ROOT / "roadmap" / "ROADMAP.active.csv"
COLS = ["requirement_id", "source", "requirement", "design_component", "implementation",
        "tests", "evidence", "work_ids", "status"]


def build() -> tuple[str, list[str]]:
    data = yaml.safe_load(SRC.read_text(encoding="utf-8"))
    work_ids = {r["work_id"] for r in csv.DictReader(ACTIVE.read_text(encoding="utf-8").splitlines())}
    problems: list[str] = []
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLS, lineterminator="\n")
    w.writeheader()
    seen = set()
    for r in data["requirements"]:
        if r["id"] in seen:
            problems.append(f"duplicate requirement id {r['id']}")
        seen.add(r["id"])
        for p in r.get("impl", []) + r.get("tests", []) + r.get("evidence", []):
            if not (ROOT / p.split("::")[0]).exists():
                problems.append(f"{r['id']}: missing path {p}")
        for wid in r.get("work", []):
            if wid not in work_ids:
                problems.append(f"{r['id']}: unknown Work ID {wid}")
        if r["status"] == "TESTED" and not r.get("tests"):
            problems.append(f"{r['id']}: TESTED without tests")
        w.writerow({
            "requirement_id": r["id"], "source": r["src"], "requirement": r["req"],
            "design_component": r["design"], "implementation": ";".join(r.get("impl", [])),
            "tests": ";".join(r.get("tests", [])), "evidence": ";".join(r.get("evidence", [])),
            "work_ids": ";".join(r.get("work", [])), "status": r["status"],
        })
    return buf.getvalue(), problems


def main(argv: list[str]) -> int:
    content, problems = build()
    for p in problems:
        print("PROBLEM:", p)
    if "--check" in argv:
        stale = not OUT.exists() or OUT.read_text(encoding="utf-8") != content
        if stale:
            print("REQUIREMENTS_TRACEABILITY.csv is stale; run tools/build_traceability.py")
        return 1 if (stale or problems) else 0
    OUT.write_text(content, encoding="utf-8")
    print(f"wrote {OUT.name}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
