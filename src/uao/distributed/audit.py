"""Tamper-evident audit chain (ADR-0010), separate from operational logs/events.

Each record stores ``prev_hash`` and ``hash = sha256(prev_hash | canonical(record))``.
Appends are serialised: SQLite via ``BEGIN IMMEDIATE``; PostgreSQL via a
transaction-scoped advisory lock. :func:`verify_chain` recomputes the chain and
reports the first broken sequence number. This detects modification, deletion
and reordering of records; anchoring the head hash outside the database
(``uao dist audit-head``) is required to detect a full tail rewrite by someone
with database write access (residual risk, ADR-0010).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..store import SqlStore, Tx, dumps
from .common import now

GENESIS = "0" * 64
_LOCK_KEY = 727275
_KEYS = ("at", "actor", "action", "resource_type", "resource_id", "tenant_id", "outcome", "detail_json", "trace_id")


def _canonical(record: dict[str, Any]) -> str:
    data = {k: record[k] for k in _KEYS}
    data["at"] = f"{float(data['at']):.6f}"
    return json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)


def _hash(prev: str, record: dict[str, Any]) -> str:
    return hashlib.sha256((prev + "|" + _canonical(record)).encode()).hexdigest()


def audit(tx: Tx, *, actor: str, action: str, resource_type: str, resource_id: str, tenant_id: str,
          outcome: str = "ok", detail: dict | None = None, trace_id: str = "") -> str:
    if tx.store.dialect == "postgresql":
        tx.execute("SELECT pg_advisory_xact_lock(?)", (_LOCK_KEY,))
    last = tx.query_one("SELECT hash FROM uao_audit_chain ORDER BY seq DESC LIMIT 1")
    prev = last["hash"] if last else GENESIS
    record = {
        "at": round(now(), 6), "actor": actor, "action": action, "resource_type": resource_type,
        "resource_id": resource_id, "tenant_id": tenant_id, "outcome": outcome,
        "detail_json": dumps(detail or {}), "trace_id": trace_id,
    }
    digest = _hash(prev, record)
    tx.execute(
        "INSERT INTO uao_audit_chain(at, actor, action, resource_type, resource_id, tenant_id, outcome,"
        " detail_json, trace_id, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (record["at"], actor, action, resource_type, resource_id, tenant_id, outcome, record["detail_json"],
         trace_id, prev, digest),
    )
    return digest


def verify_chain(store: SqlStore) -> dict[str, Any]:
    prev = GENESIS
    count = 0
    last_seq = 0
    while True:
        rows = store.query("SELECT * FROM uao_audit_chain WHERE seq > ? ORDER BY seq LIMIT 1000", (last_seq,))
        if not rows:
            break
        for row in rows:
            if row["prev_hash"] != prev or _hash(prev, row) != row["hash"]:
                return {"ok": False, "records": count, "broken_at_seq": row["seq"]}
            prev = row["hash"]
            count += 1
            last_seq = row["seq"]
    return {"ok": True, "records": count, "head": prev}
