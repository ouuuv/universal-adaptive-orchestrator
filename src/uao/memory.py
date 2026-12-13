"""Memory & Knowledge Resolver.

Separates durable project knowledge from transient workflow state. A fact is
only trusted when it carries a source, owner and trust label; conflicting facts
are recorded instead of overwritten (UAO-DOC-03 section 9).
"""

from __future__ import annotations

from typing import Any

from .db import Database, dumps, loads
from .events import EventStore
from .models import MemoryFact, TrustLabel, utcnow

_TRUST_RANK = {
    TrustLabel.REJECTED: 0,
    TrustLabel.UNVERIFIED: 1,
    TrustLabel.VALIDATED: 2,
    TrustLabel.APPROVED: 3,
}


class MemoryResolver:
    def __init__(self, db: Database, events: EventStore) -> None:
        self.db = db
        self.events = events

    def add_fact(
        self,
        *,
        key: str,
        value: Any,
        source: str,
        owner: str,
        trust: TrustLabel = TrustLabel.UNVERIFIED,
        scope: str = "default",
    ) -> MemoryFact:
        current = self._active(key, scope)
        if current is not None:
            if current.value == value:
                return current
            if _TRUST_RANK[trust] >= _TRUST_RANK[current.trust]:
                fact = MemoryFact(
                    key=key,
                    value=value,
                    source=source,
                    owner=owner,
                    trust=trust,
                    scope=scope,
                    version=current.version + 1,
                )
                self._insert(fact)
                self.db.execute(
                    "UPDATE memory_facts SET superseded_by = ? WHERE fact_id = ?",
                    (fact.fact_id, current.fact_id),
                )
                self.events.emit(
                    "memory.superseded",
                    subject=key,
                    data={"old": current.fact_id, "new": fact.fact_id, "trust": trust.value},
                )
                return fact
            # Lower-trust fact cannot overwrite a higher-trust one.
            self.events.emit(
                "memory.conflict",
                subject=key,
                data={
                    "kept": current.fact_id,
                    "rejected_value_source": source,
                    "kept_trust": current.trust.value,
                    "incoming_trust": trust.value,
                },
            )
            return current
        fact = MemoryFact(key=key, value=value, source=source, owner=owner, trust=trust, scope=scope)
        self._insert(fact)
        return fact

    def resolve(self, key: str, *, scope: str = "default") -> MemoryFact | None:
        return self._active(key, scope)

    def search(self, query: str, *, limit: int = 50) -> list[MemoryFact]:
        rows = self.db.query(
            """SELECT * FROM memory_facts
               WHERE superseded_by IS NULL AND (key LIKE ? OR value_json LIKE ?)
               ORDER BY created_at DESC LIMIT ?""",
            (f"%{query}%", f"%{query}%", limit),
        )
        return [self._row_to_fact(row) for row in rows]

    def history(self, key: str) -> list[MemoryFact]:
        rows = self.db.query(
            "SELECT * FROM memory_facts WHERE key = ? ORDER BY version", (key,)
        )
        return [self._row_to_fact(row) for row in rows]

    def _active(self, key: str, scope: str) -> MemoryFact | None:
        row = self.db.query_one(
            """SELECT * FROM memory_facts
               WHERE key = ? AND scope = ? AND superseded_by IS NULL
               ORDER BY version DESC LIMIT 1""",
            (key, scope),
        )
        return self._row_to_fact(row) if row else None

    def _insert(self, fact: MemoryFact) -> None:
        self.db.execute(
            """INSERT INTO memory_facts
               (fact_id, key, value_json, source, owner, trust, scope, version,
                created_at, superseded_by)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                fact.fact_id,
                fact.key,
                dumps(fact.value),
                fact.source,
                fact.owner,
                fact.trust.value,
                fact.scope,
                fact.version,
                utcnow().isoformat(),
                fact.superseded_by,
            ),
        )

    @staticmethod
    def _row_to_fact(row: dict) -> MemoryFact:
        return MemoryFact(
            fact_id=row["fact_id"],
            key=row["key"],
            value=loads(row["value_json"]),
            source=row["source"],
            owner=row["owner"],
            trust=TrustLabel(row["trust"]),
            scope=row["scope"],
            version=row["version"],
            created_at=row["created_at"],
            superseded_by=row["superseded_by"],
        )
