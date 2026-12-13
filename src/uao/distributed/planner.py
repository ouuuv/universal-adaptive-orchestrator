"""Deterministic, explainable goal planner for the distributed runtime (ADR-0012).

When a goal is submitted without explicit steps, candidate capabilities are
scored against the goal text and constraints. Scoring is deterministic and the
full ranking is returned as an explanation. The planner only *proposes*; the
submission path still validates every step against active capabilities, and
authorisation is decided by deterministic policy (roles, approvals, quotas),
never by the planner (prompt-injection resistant: goal text cannot grant
permissions or change lifecycle).
"""

from __future__ import annotations

import re
from typing import Any

from ..store import SqlStore, loads
from .common import DistError

TOKEN = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)


def _tokens(text: str) -> set[str]:
    return {t for t in TOKEN.split(text.lower()) if len(t) > 1}


def plan_goal(store: SqlStore, tenant_id: str, goal: str, constraints: dict[str, Any]) -> tuple[list[dict], dict]:
    goal_tokens = _tokens(goal)
    exclude = set(constraints.get("exclude_capabilities") or [])
    max_risk = constraints.get("max_risk", "medium")
    risk_rank = {"low": 0, "medium": 1, "high": 2, "critical": 3, "unassessed": 4}
    rows = store.query("SELECT c.capability_id, c.tenant_id, c.manifest_json, s.successes, s.failures,"
                       " s.total_latency_ms, s.circuit_open_until FROM uao_capabilities c LEFT JOIN"
                       " uao_capability_stats s ON s.capability_id=c.capability_id WHERE c.lifecycle_state='active'")
    ranking = []
    for row in rows:
        if row["tenant_id"] not in ("*", tenant_id) or row["capability_id"] in exclude:
            continue
        m = loads(row["manifest_json"], {})
        if risk_rank.get(m.get("risk_class", "unassessed"), 4) > risk_rank.get(max_risk, 1):
            continue
        corpus = " ".join([m.get("name", ""), m.get("description", ""), " ".join(m.get("tags", []))]
                          + [o["name"] for o in m.get("operations", [])])
        overlap = goal_tokens & _tokens(corpus)
        if not overlap:
            continue
        succ, fail = int(row["successes"] or 0), int(row["failures"] or 0)
        reliability = (succ + 1) / (succ + fail + 2)  # Laplace-smoothed success rate
        relevance = len(overlap) / max(len(goal_tokens), 1)
        score = round(0.7 * relevance + 0.3 * reliability, 6)
        ranking.append({"capability_id": row["capability_id"], "operation": m["operations"][0]["name"],
                        "score": score, "relevance": round(relevance, 4), "reliability": round(reliability, 4),
                        "matched": sorted(overlap)})
    if not ranking:
        raise DistError("no active capability matches the goal; supply explicit steps or activate a capability")
    ranking.sort(key=lambda r: (-r["score"], r["capability_id"]))
    chosen = ranking[: int(constraints.get("max_steps", 3))]
    steps, prev = [], None
    for i, c in enumerate(chosen, 1):
        step = {"id": f"step{i}", "capability": c["capability_id"], "operation": c["operation"],
                "input": dict(constraints.get("input") or {"text": goal}), "depends_on": [prev] if prev else []}
        steps.append(step)
        prev = step["id"]
    return steps, {"mode": "heuristic", "ranking": ranking[:10], "chosen": [c["capability_id"] for c in chosen],
                   "policy": "planner proposes only; authorisation by deterministic policy"}
