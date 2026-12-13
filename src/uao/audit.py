"""Tamper-evident audit trail, separate from diagnostic logs."""

from __future__ import annotations

from typing import Any

from .db import Database, dumps, loads
from .models import utcnow


class AuditLog:
    def __init__(self, db: Database) -> None:
        self.db = db

    def record(
        self,
        *,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str,
        outcome: str = "success",
        detail: dict[str, Any] | None = None,
        trace_id: str = "",
    ) -> None:
        self.db.execute(
            """INSERT INTO audit
               (at, actor, action, resource_type, resource_id, outcome, detail_json, trace_id)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                utcnow().isoformat(),
                actor,
                action,
                resource_type,
                resource_id,
                outcome,
                dumps(detail or {}),
                trace_id,
            ),
        )

    def list(self, *, limit: int = 200, resource_id: str | None = None) -> list[dict]:
        if resource_id:
            rows = self.db.query(
                "SELECT * FROM audit WHERE resource_id = ? ORDER BY id DESC LIMIT ?",
                (resource_id, limit),
            )
        else:
            rows = self.db.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
        for row in rows:
            row["detail"] = loads(row.pop("detail_json"), {})
        return rows
