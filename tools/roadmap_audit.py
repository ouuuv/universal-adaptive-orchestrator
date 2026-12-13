#!/usr/bin/env python3
"""Reproducible audit of a UAO roadmap CSV (Work IDs, dependencies, cycles).

Usage: python3 tools/roadmap_audit.py [path/to/ROADMAP.csv] [--json]

Checks: row count, phase count, Work ID format and uniqueness, that every
dependency references an existing Work ID, self-dependencies, and dependency
cycles (Tarjan strongly connected components). Exit code 0 = no problems,
1 = problems found. The script never modifies the input file.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

ID_RE = re.compile(r"^UAO-P[0-9]{2}-[0-9]{3}$")
NONE_TOKENS = {"", "—", "-", "none", "None"}


def parse_deps(raw: str) -> list[str]:
    parts = re.split(r"[;,|\s]+", (raw or "").strip())
    return [p for p in parts if p and p not in NONE_TOKENS]


def tarjan(graph: dict[str, list[str]]) -> list[list[str]]:
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    out: list[list[str]] = []
    counter = [0]

    def strong(v: str) -> None:
        # iterative to avoid recursion limits
        work = [(v, iter(graph.get(v, [])))]
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        while work:
            node, it = work[-1]
            advanced = False
            for w in it:
                if w not in graph:
                    continue
                if w not in index:
                    index[w] = low[w] = counter[0]
                    counter[0] += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(graph.get(w, []))))
                    advanced = True
                    break
                if w in on:
                    low[node] = min(low[node], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                if len(comp) > 1 or node in graph.get(node, []):
                    out.append(sorted(comp))

    for v in graph:
        if v not in index:
            strong(v)
    return out


def audit(path: Path) -> dict:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    rows = list(csv.DictReader(text.splitlines()))
    ids = [r["work_id"].strip() for r in rows]
    dup = sorted(k for k, v in Counter(ids).items() if v > 1)
    bad = sorted(i for i in ids if not ID_RE.match(i))
    dep_col = "dependencies_active" if rows and "dependencies_active" in rows[0] else "dependencies"
    graph = {r["work_id"].strip(): parse_deps(r.get(dep_col, "")) for r in rows}
    known = set(ids)
    missing = sorted({(k, d) for k, ds in graph.items() for d in ds if d not in known})
    selfdep = sorted(k for k, ds in graph.items() if k in ds)
    sccs = tarjan(graph)
    edges_in_cycles = sorted(
        (a, b) for comp in sccs for a in comp for b in graph[a] if b in comp
    )
    phases = Counter(r["phase"].strip() for r in rows)
    statuses = Counter(r["status"].strip() for r in rows)
    report = {
        "file": str(path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "rows": len(rows),
        "phases": dict(sorted(phases.items())),
        "phase_count": len(phases),
        "statuses": dict(statuses),
        "duplicate_ids": dup,
        "malformed_ids": bad,
        "missing_dependencies": [list(m) for m in missing],
        "self_dependencies": selfdep,
        "dependency_column": dep_col,
        "edge_count": sum(len(v) for v in graph.values()),
        "cycles_scc": sccs,
        "edges_in_cycles": [list(e) for e in edges_in_cycles],
    }
    report["ok"] = not (dup or bad or missing or selfdep or sccs)
    return report


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    path = Path(args[0]) if args else Path("roadmap/ROADMAP.csv")
    rep = audit(path)
    if "--json" in argv:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        for k, v in rep.items():
            print(f"{k}: {v}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
