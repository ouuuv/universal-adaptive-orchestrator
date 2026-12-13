"""Dialect-aware SQL store for the distributed runtime (ADR-0006).

One small abstraction over SQLite (single node / tests) and PostgreSQL
(distributed deployments). Callers write SQL with ``?`` placeholders; the
PostgreSQL dialect rewrites them to ``%s``. Transactions are explicit:

* SQLite: ``BEGIN IMMEDIATE`` takes the database write lock up front, so a
  transaction that reads-then-writes is serialised against every other writer
  (in this process and in other processes sharing the file).
* PostgreSQL: ``READ COMMITTED`` plus explicit row locks (``FOR UPDATE`` /
  ``FOR UPDATE SKIP LOCKED``) where the caller needs them.

Transient failures (SQLite ``database is locked``, PostgreSQL deadlock /
serialization / connection loss) are retried with jittered backoff by
:meth:`SqlStore.run_tx`.
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar
from urllib.parse import urlparse

T = TypeVar("T")


class StoreError(Exception):
    """Base error of the store layer."""


class TransientStoreError(StoreError):
    """A retryable failure (lock contention, deadlock, lost connection)."""


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def loads(value: Any, default: Any = None) -> Any:
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


_QMARK = re.compile(r"\?")


class Tx:
    """A live transaction handle passed to callers."""

    def __init__(self, store: "SqlStore", conn: Any) -> None:
        self.store = store
        self.conn = conn

    def execute(self, sql: str, params: tuple | list = ()) -> int:
        cur = self.store._cursor(self.conn)
        cur.execute(self.store._sql(sql), tuple(params))
        return cur.rowcount if cur.rowcount is not None else 0

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        cur = self.store._cursor(self.conn)
        cur.execute(self.store._sql(sql), tuple(params))
        rows = cur.fetchall()
        return [self.store._row(cur, r) for r in rows]

    def query_one(self, sql: str, params: tuple | list = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: tuple | list = ()) -> Any:
        row = self.query_one(sql, params)
        if not row:
            return None
        return next(iter(row.values()))


class SqlStore:
    """Thread-safe store with one connection per thread."""

    def __init__(self, url: str, *, busy_timeout_ms: int = 10000) -> None:
        self.url = url
        parsed = urlparse(url)
        if parsed.scheme in ("sqlite", "sqlite3"):
            self.dialect = "sqlite"
            # SQLAlchemy-style: sqlite:///relative.db, sqlite:////abs/path.db
            rest = url.split("://", 1)[1]
            path = rest[1:] if rest.startswith("/") else rest
            self.path = path or ":memory:"
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        elif parsed.scheme in ("postgresql", "postgres"):
            self.dialect = "postgresql"
            self.path = ""
            try:
                import psycopg  # noqa: F401
            except ImportError as exc:  # pragma: no cover - depends on install
                raise StoreError(
                    "PostgreSQL support requires 'psycopg[binary]' (pip install uao[postgres])"
                ) from exc
        else:
            raise StoreError(f"unsupported store URL scheme: {parsed.scheme!r}")
        self.busy_timeout_ms = busy_timeout_ms
        self._local = threading.local()
        self._all_conns: list[Any] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ dialect
    @property
    def for_update(self) -> str:
        return " FOR UPDATE" if self.dialect == "postgresql" else ""

    @property
    def skip_locked(self) -> str:
        return " FOR UPDATE SKIP LOCKED" if self.dialect == "postgresql" else ""

    def _sql(self, sql: str) -> str:
        if self.dialect == "postgresql":
            return _QMARK.sub("%s", sql)
        return sql

    def _cursor(self, conn: Any) -> Any:
        return conn.cursor()

    @staticmethod
    def _row(cur: Any, row: Any) -> dict:
        if isinstance(row, dict):
            return dict(row)
        if isinstance(row, sqlite3.Row):
            return dict(row)
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))

    # ------------------------------------------------------------------ connections
    def _connect(self) -> Any:
        if self.dialect == "sqlite":
            conn = sqlite3.connect(
                self.path, timeout=self.busy_timeout_ms / 1000, isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
            if self.path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            return conn
        import psycopg
        from psycopg.rows import dict_row

        # A paused/stopped process must not hold row locks forever (fencing liveness):
        # idle-in-transaction sessions are terminated by the server, and lock waits are bounded.
        import os

        idle_ms = int(os.environ.get("UAO_PG_IDLE_TX_TIMEOUT_MS", "10000"))
        lock_ms = int(os.environ.get("UAO_PG_LOCK_TIMEOUT_MS", "5000"))
        conn = psycopg.connect(
            self.url, autocommit=True, row_factory=dict_row, connect_timeout=10,
            options=f"-c idle_in_transaction_session_timeout={idle_ms} -c lock_timeout={lock_ms}",
        )
        return conn

    def _conn(self) -> Any:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
            with self._lock:
                self._all_conns.append(conn)
        return conn

    def _drop_conn(self) -> None:
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover - best effort
                pass

    def close(self) -> None:
        with self._lock:
            for conn in self._all_conns:
                try:
                    conn.close()
                except Exception:  # pragma: no cover
                    pass
            self._all_conns.clear()
        self._local = threading.local()

    # ------------------------------------------------------------------ transactions
    @contextmanager
    def tx(self) -> Iterator[Tx]:
        conn = self._conn()
        try:
            if self.dialect == "sqlite":
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield Tx(self, conn)
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            else:
                with conn.transaction():
                    yield Tx(self, conn)
        except Exception as exc:
            if self._is_transient(exc):
                if self._is_connection_loss(exc):
                    self._drop_conn()
                raise TransientStoreError(str(exc)) from exc
            raise

    def run_tx(self, fn: Callable[[Tx], T], *, attempts: int = 8) -> T:
        """Run ``fn`` in a transaction, retrying transient failures."""
        delay = 0.01
        for attempt in range(1, attempts + 1):
            try:
                with self.tx() as tx:
                    return fn(tx)
            except TransientStoreError:
                if attempt == attempts:
                    raise
                time.sleep(delay + random.random() * delay)
                delay = min(delay * 2, 0.5)
        raise AssertionError("unreachable")  # pragma: no cover

    def _is_transient(self, exc: Exception) -> bool:
        if isinstance(exc, sqlite3.OperationalError):
            msg = str(exc).lower()
            return "locked" in msg or "busy" in msg
        if self.dialect == "postgresql":
            import psycopg

            if isinstance(exc, (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure,
                                psycopg.errors.LockNotAvailable)):
                return True
            if isinstance(exc, psycopg.OperationalError):
                return True
        return False

    def _is_connection_loss(self, exc: Exception) -> bool:
        if self.dialect != "postgresql":
            return False
        import psycopg

        return isinstance(exc, psycopg.OperationalError)

    # ------------------------------------------------------------------ autocommit helpers
    def execute(self, sql: str, params: tuple | list = ()) -> int:
        return self.run_tx(lambda tx: tx.execute(sql, params))

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        conn = self._conn()
        try:
            cur = self._cursor(conn)
            cur.execute(self._sql(sql), tuple(params))
            return [self._row(cur, r) for r in cur.fetchall()]
        except Exception as exc:
            if self._is_connection_loss(exc):
                self._drop_conn()
            raise

    def query_one(self, sql: str, params: tuple | list = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: tuple | list = ()) -> Any:
        row = self.query_one(sql, params)
        return next(iter(row.values())) if row else None

    def executescript(self, statements: list[str]) -> None:
        def _run(tx: Tx) -> None:
            for stmt in statements:
                if stmt.strip():
                    tx.execute(stmt)

        self.run_tx(_run)

    def ping(self) -> bool:
        try:
            return self.scalar("SELECT 1") == 1
        except Exception:
            return False
