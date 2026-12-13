"""Logical, dialect-independent backup and restore (ADR-0006, runbook RB-04).

``backup`` writes a gzip JSON-lines file: a header (schema version, tables,
created_at), then one line per row, then a trailer with per-table row counts
and a SHA-256 over all row lines. Each table is read inside one transaction
(on PostgreSQL a REPEATABLE READ snapshot covers the whole backup) so the
backup is consistent. ``restore`` refuses to run into a store that already has
workflow data (never overwrites), verifies the checksum, applies migrations up
to the backup's schema version, inserts rows and fixes serial sequences.
Restoring SQLite backups into PostgreSQL and vice versa is supported.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from typing import Any

from ..store import MIGRATIONS, SqlStore, migrate, schema_version

SERIAL_COLUMNS = {"uao_events": "seq", "uao_outbox": "seq", "uao_dead_letters": "id", "uao_node_events": "id",
                  "uao_audit_chain": "seq"}


def _tables(version: int) -> list[str]:
    out: list[str] = []
    for mig in MIGRATIONS:
        if mig.version <= version:
            out.extend(mig.tables)
    return out


def backup(store: SqlStore, path: str) -> dict[str, Any]:
    version = schema_version(store)
    tables = _tables(version)
    digest = hashlib.sha256()
    counts: dict[str, int] = {}
    started = time.time()
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "header", "format": "uao-backup-v1", "schema_version": version,
                             "dialect": store.dialect, "tables": tables, "created_at": started}) + "\n")

        def _dump(tx) -> None:
            if store.dialect == "postgresql":
                tx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            for table in tables:
                rows = tx.query(f"SELECT * FROM {table}")
                counts[table] = len(rows)
                for row in rows:
                    line = json.dumps({"t": table, "r": row}, sort_keys=True, default=str)
                    digest.update(line.encode())
                    fh.write(line + "\n")

        store.run_tx(_dump)
        fh.write(json.dumps({"type": "trailer", "counts": counts, "sha256": digest.hexdigest()}) + "\n")
    return {"path": path, "schema_version": version, "rows": sum(counts.values()), "counts": counts,
            "sha256": digest.hexdigest(), "seconds": round(time.time() - started, 3)}


def restore(store: SqlStore, path: str) -> dict[str, Any]:
    started = time.time()
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    header, trailer = json.loads(lines[0]), json.loads(lines[-1])
    if header.get("format") != "uao-backup-v1" or trailer.get("type") != "trailer":
        raise ValueError("not a UAO backup file")
    digest = hashlib.sha256()
    for line in lines[1:-1]:
        digest.update(line.encode())
    if digest.hexdigest() != trailer["sha256"]:
        raise ValueError("backup checksum mismatch: file is corrupt or was modified")
    migrate(store, target=header["schema_version"])
    if any(int(store.scalar(f"SELECT COUNT(*) FROM {t}") or 0) for t in header["tables"]):
        raise ValueError("target store is not empty; restore only into a fresh store (no overwrite)")

    def _load(tx) -> dict[str, int]:
        counts: dict[str, int] = {}
        for line in lines[1:-1]:
            rec = json.loads(line)
            row = rec["r"]
            cols = list(row)
            tx.execute(f"INSERT INTO {rec['t']}({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                       tuple(row[c] for c in cols))
            counts[rec["t"]] = counts.get(rec["t"], 0) + 1
        if store.dialect == "postgresql":
            for table, col in SERIAL_COLUMNS.items():
                if table in header["tables"]:
                    tx.execute(f"SELECT setval(pg_get_serial_sequence('{table}', '{col}'),"
                               f" COALESCE((SELECT MAX({col}) FROM {table}), 0) + 1, false)")
        # leases from the old cluster are meaningless after restore
        tx.execute("UPDATE uao_partitions SET owner_id=NULL, lease_until=0")
        tx.execute("UPDATE uao_replicas SET last_seen=0")
        return counts

    counts = store.run_tx(_load)
    if counts != {k: v for k, v in trailer["counts"].items() if v}:
        raise ValueError(f"row count mismatch after restore: {counts} vs {trailer['counts']}")
    return {"restored_rows": sum(counts.values()), "schema_version": header["schema_version"],
            "backup_created_at": header["created_at"], "seconds": round(time.time() - started, 3)}
