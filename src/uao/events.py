"""Append-only event history (CloudEvents-shaped envelopes)."""

from __future__ import annotations

from typing import Any

from .db import Database, dumps, loads
from .models import Event


class EventStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def append(self, event: Event) -> Event:
        seq = self.db.execute(
            """INSERT INTO events
               (event_id, type, source, subject, time, tenant_id, workflow_id,
                task_id, capability_id, schema_version, data_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event.event_id,
                event.type,
                event.source,
                event.subject,
                event.time.isoformat(),
                event.tenant_id,
                event.workflow_id,
                event.task_id,
                event.capability_id,
                event.schema_version,
                dumps(event.data),
            ),
        )
        event.seq = seq
        return event

    def emit(self, type: str, **kwargs: Any) -> Event:
        return self.append(Event(type=type, **kwargs))

    def list(
        self,
        *,
        workflow_id: str | None = None,
        task_id: str | None = None,
        capability_id: str | None = None,
        limit: int = 200,
    ) -> list[Event]:
        clauses: list[str] = []
        params: list[Any] = []
        if workflow_id:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        if capability_id:
            clauses.append("capability_id = ?")
            params.append(capability_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.query(
            f"SELECT * FROM events {where} ORDER BY seq DESC LIMIT ?",
            (*params, limit),
        )
        return [self._row_to_event(row) for row in rows]

    @staticmethod
    def _row_to_event(row: dict) -> Event:
        return Event(
            event_id=row["event_id"],
            type=row["type"],
            source=row["source"],
            subject=row["subject"],
            time=row["time"],
            tenant_id=row["tenant_id"],
            workflow_id=row["workflow_id"],
            task_id=row["task_id"],
            capability_id=row["capability_id"],
            schema_version=row["schema_version"],
            data=loads(row["data_json"], {}),
            seq=row["seq"],
        )
