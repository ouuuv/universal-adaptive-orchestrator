"""Roadmap / work registry.

The architecture makes the roadmap the mandatory entry point for any change to
the product (UAO-DOC-01, UAO-DOC-05 section 8). This module loads the shipped
CSV, validates identifiers and dependencies, detects duplicate work and refuses
to close an item without evidence.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

from .db import Database, dumps, loads
from .errors import NotFoundError, ValidationError
from .models import WorkItem, utcnow

DEP_SPLIT = re.compile(r"[,;]")
TOKEN_SPLIT = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)


def _parse_deps(raw: str) -> list[str]:
    if not raw:
        return []
    parts = [p.strip() for p in DEP_SPLIT.split(raw)]
    return [p for p in parts if p and p not in ("—", "-", "–")]


def _tokens(text: str) -> set[str]:
    return {t for t in TOKEN_SPLIT.split(text.lower()) if len(t) > 1}


class RoadmapRegistry:
    def __init__(self, db: Database, csv_path: str | Path) -> None:
        self.db = db
        self.csv_path = Path(csv_path)

    # ------------------------------------------------------------------ loading
    def load_csv(self) -> list[WorkItem]:
        if not self.csv_path.exists():
            raise NotFoundError(f"roadmap not found: {self.csv_path}")
        items: list[WorkItem] = []
        with self.csv_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                row = {k.strip().lstrip("\ufeff"): (v or "").strip() for k, v in row.items()}
                if not row.get("work_id"):
                    continue
                items.append(
                    WorkItem(
                        work_id=row["work_id"],
                        phase=row["phase"],
                        title=row["title"],
                        description=row.get("description", ""),
                        acceptance_criterion=row["acceptance_criterion"],
                        owner_role=row["suggested_owner_role"],
                        priority=row.get("priority") or "متوسط",
                        status=row.get("status") or "NOT_STARTED",
                        percent_complete=int(row.get("percent_complete") or 0),
                        dependencies=_parse_deps(row.get("dependencies", "")),
                        evidence=_parse_deps(row.get("evidence", "")),
                        blocked_by=_parse_deps(row.get("blocked_by", "")),
                        updated_at=row.get("updated_at") or None,
                    )
                )
        self._upsert(items)
        return items

    def _upsert(self, items: list[WorkItem]) -> None:
        rows = [
            (
                item.work_id,
                item.phase,
                item.title,
                item.description,
                item.acceptance_criterion,
                item.owner_role,
                item.priority,
                item.status,
                item.percent_complete,
                dumps(item.dependencies),
                dumps(item.evidence),
                dumps(item.blocked_by),
                item.updated_at.isoformat() if item.updated_at else None,
                item.change_request_id,
            )
            for item in items
        ]
        self.db.executemany(
            """INSERT INTO work_items
               (work_id, phase, title, description, acceptance_criterion, owner_role,
                priority, status, percent_complete, dependencies_json, evidence_json,
                blocked_by_json, updated_at, change_request_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(work_id) DO UPDATE SET
                 phase=excluded.phase, title=excluded.title,
                 description=excluded.description,
                 acceptance_criterion=excluded.acceptance_criterion,
                 owner_role=excluded.owner_role, priority=excluded.priority,
                 status=excluded.status, percent_complete=excluded.percent_complete,
                 dependencies_json=excluded.dependencies_json,
                 evidence_json=excluded.evidence_json,
                 blocked_by_json=excluded.blocked_by_json,
                 updated_at=excluded.updated_at""",
            rows,
        )

    # ------------------------------------------------------------------ queries
    def list_items(self, *, phase: str | None = None, status: str | None = None) -> list[WorkItem]:
        clauses: list[str] = []
        params: list[Any] = []
        if phase:
            clauses.append("phase = ?")
            params.append(phase)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.query(f"SELECT * FROM work_items {where} ORDER BY work_id", params)
        return [self._row_to_item(row) for row in rows]

    def get(self, work_id: str) -> WorkItem:
        row = self.db.query_one("SELECT * FROM work_items WHERE work_id = ?", (work_id,))
        if not row:
            raise NotFoundError(f"work item not found: {work_id}")
        return self._row_to_item(row)

    def stats(self) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT phase, status, COUNT(*) AS n FROM work_items GROUP BY phase, status"
        )
        by_phase: dict[str, int] = {}
        by_status: dict[str, int] = {}
        total = 0
        for row in rows:
            by_phase[row["phase"]] = by_phase.get(row["phase"], 0) + row["n"]
            by_status[row["status"]] = by_status.get(row["status"], 0) + row["n"]
            total += row["n"]
        return {"total": total, "by_phase": by_phase, "by_status": by_status}

    # ------------------------------------------------------------------ validation
    def validate(self) -> list[str]:
        items = self.list_items()
        problems: list[str] = []
        ids = [item.work_id for item in items]
        seen: set[str] = set()
        for work_id in ids:
            if work_id in seen:
                problems.append(f"duplicate work_id: {work_id}")
            seen.add(work_id)
        for item in items:
            for dep in item.dependencies:
                if dep == item.work_id:
                    problems.append(f"{item.work_id} depends on itself")
                elif dep not in seen:
                    problems.append(f"{item.work_id} depends on unknown {dep}")
            if item.status == "DONE" and not item.evidence:
                problems.append(f"{item.work_id} is DONE without evidence")
            if item.percent_complete == 100 and item.status != "DONE":
                problems.append(f"{item.work_id} is 100% but not DONE")
        problems.extend(self._detect_cycles(items))
        return problems

    @staticmethod
    def _detect_cycles(items: list[WorkItem]) -> list[str]:
        graph = {item.work_id: [d for d in item.dependencies if d] for item in items}
        state: dict[str, int] = {}
        problems: list[str] = []

        def visit(node: str, stack: list[str]) -> None:
            state[node] = 1
            for dep in graph.get(node, []):
                if dep not in graph:
                    continue
                if state.get(dep) == 1:
                    problems.append("dependency cycle: " + " -> ".join(stack + [dep]))
                elif state.get(dep, 0) == 0:
                    visit(dep, stack + [dep])
            state[node] = 2

        for node in graph:
            if state.get(node, 0) == 0:
                visit(node, [node])
        return problems

    # ------------------------------------------------------------------ mutation
    def create_item(self, item: WorkItem) -> WorkItem:
        if self.db.query_one("SELECT 1 FROM work_items WHERE work_id = ?", (item.work_id,)):
            raise ValidationError(f"work_id already exists: {item.work_id}")
        self._upsert([item])
        return item

    def find_similar(self, title: str, *, threshold: float = 0.5) -> list[dict[str, Any]]:
        target = _tokens(title)
        matches: list[dict[str, Any]] = []
        for item in self.list_items():
            other = _tokens(item.title)
            if not target or not other:
                continue
            score = len(target & other) / len(target | other)
            if score >= threshold:
                matches.append({"work_id": item.work_id, "title": item.title, "score": round(score, 3)})
        return sorted(matches, key=lambda m: m["score"], reverse=True)

    def add_evidence(self, work_id: str, evidence: str) -> WorkItem:
        item = self.get(work_id)
        if not evidence.strip():
            raise ValidationError("evidence must not be empty")
        if evidence not in item.evidence:
            item.evidence.append(evidence)
        item.updated_at = utcnow()
        self._upsert([item])
        return item

    def close(self, work_id: str, evidence: str) -> WorkItem:
        item = self.add_evidence(work_id, evidence)
        item.status = "DONE"
        item.percent_complete = 100
        item.updated_at = utcnow()
        self._upsert([item])
        return item

    @staticmethod
    def _row_to_item(row: dict) -> WorkItem:
        return WorkItem(
            work_id=row["work_id"],
            phase=row["phase"],
            title=row["title"],
            description=row["description"],
            acceptance_criterion=row["acceptance_criterion"],
            owner_role=row["owner_role"],
            priority=row["priority"],
            status=row["status"],
            percent_complete=row["percent_complete"],
            dependencies=loads(row["dependencies_json"], []),
            evidence=loads(row["evidence_json"], []),
            blocked_by=loads(row["blocked_by_json"], []),
            updated_at=row["updated_at"],
            change_request_id=row["change_request_id"],
        )
