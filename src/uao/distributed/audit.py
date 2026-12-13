"""Tamper-evident audit chain (ADR-0010), separate from operational logs/events.

Each record stores ``prev_hash`` and ``hash = sha256(prev_hash | canonical(record))``.
Appends are serialised: SQLite via ``BEGIN IMMEDIATE``; PostgreSQL via a
transaction-scoped advisory lock. :func:`verify_chain` recomputes the chain and
reports the first broken sequence number. This detects modification, deletion
and reordering of records.

External anchoring (ADR-0022): someone with database write access can delete
or rewrite the *tail* of the chain and recompute the hashes. To detect that,
replicas periodically write signed **anchors** ``{seq, head, records, at,
prev, mac}`` outside the database: an append-only file (one JSON line per
anchor, ``flock``-serialised) and optionally an HTTP witness. ``mac`` is
HMAC-SHA256 under a key that is not stored in the database, and ``prev`` chains
the anchors so edits to the anchor file are detected too.
:func:`verify_with_anchors` checks that every anchored ``(seq, head)`` still
exists in the database chain. Residual risk: an attacker who controls both the
database and the anchor file **and** the anchor key, or who deletes the newest
anchor lines and the matching tail, is only caught by a remote witness that
he does not control.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import logging
import os
import threading
from pathlib import Path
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
    return {"ok": True, "records": count, "head": prev, "seq": last_seq}


# ====================================================================== external anchoring (ADR-0022)
log = logging.getLogger("uao.audit")


def _anchor_body(a: dict[str, Any]) -> bytes:
    return json.dumps({k: a[k] for k in ("v", "seq", "head", "records", "at", "source", "prev")},
                      sort_keys=True, separators=(",", ":")).encode()


def anchor_digest(a: dict[str, Any]) -> str:
    return hashlib.sha256(_anchor_body(a)).hexdigest()


def load_key(path: str) -> bytes:
    key = Path(path).read_bytes().strip()
    if len(key) < 32:
        raise ValueError("audit anchor key must be at least 32 bytes")
    return key


def read_anchors(path: str) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def make_anchor(store: SqlStore, key: bytes, *, prev: str, source: str) -> dict[str, Any] | None:
    """Sign the current chain head. Returns None when the chain is empty."""
    row = store.query_one("SELECT seq, hash FROM uao_audit_chain ORDER BY seq DESC LIMIT 1")
    if not row:
        return None
    count = store.query_one("SELECT COUNT(*) AS n FROM uao_audit_chain WHERE seq <= ?", (row["seq"],))
    a = {"v": 1, "seq": int(row["seq"]), "head": row["hash"], "records": int(count["n"]),
         "at": round(now(), 3), "source": source, "prev": prev}
    a["mac"] = hmac.new(key, _anchor_body(a), hashlib.sha256).hexdigest()
    return a


def append_anchor(path: str, anchor: dict[str, Any]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.write(json.dumps(anchor, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def anchor_now(store: SqlStore, *, path: str, key: bytes, source: str,
               witness_url: str | None = None, witness_token: str | None = None) -> dict[str, Any] | None:
    """Append a new anchor if the head moved since the last anchor in ``path``."""
    with open(path, "a"):
        pass
    fd = os.open(path, os.O_RDWR)
    with os.fdopen(fd, "r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
            last = json.loads(lines[-1]) if lines else None
            prev = anchor_digest(last) if last else "0" * 64
            a = make_anchor(store, key, prev=prev, source=source)
            if a is None or (last and last["seq"] == a["seq"] and last["head"] == a["head"]):
                return None
            fh.seek(0, os.SEEK_END)
            fh.write(json.dumps(a, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    if witness_url:
        _send_witness(witness_url, a, witness_token)
    return a


def _send_witness(url: str, anchor: dict[str, Any], token: str | None) -> None:
    import requests

    from ..security.egress import check_egress

    check_egress(url)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = requests.post(url, json=anchor, headers=headers, timeout=10, allow_redirects=False)
    if resp.status_code >= 300:
        raise RuntimeError(f"audit witness returned {resp.status_code}")


def verify_with_anchors(store: SqlStore, anchors: list[dict[str, Any]], key: bytes) -> dict[str, Any]:
    """Verify the DB chain *and* that every signed anchor is still part of it."""
    chain = verify_chain(store)
    problems: list[dict[str, Any]] = []
    prev = "0" * 64
    for i, a in enumerate(anchors):
        expect_mac = hmac.new(key, _anchor_body(a), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect_mac, str(a.get("mac", ""))):
            problems.append({"anchor": i, "problem": "bad_mac"})
            prev = anchor_digest(a)
            continue
        if a["prev"] != prev:
            problems.append({"anchor": i, "problem": "anchor_chain_broken"})
        prev = anchor_digest(a)
        row = store.query_one("SELECT hash FROM uao_audit_chain WHERE seq = ?", (a["seq"],))
        if row is None:
            problems.append({"anchor": i, "problem": "anchored_record_missing", "seq": a["seq"]})
        elif row["hash"] != a["head"]:
            problems.append({"anchor": i, "problem": "anchored_hash_mismatch", "seq": a["seq"]})
        else:
            n = store.query_one("SELECT COUNT(*) AS n FROM uao_audit_chain WHERE seq <= ?", (a["seq"],))["n"]
            if int(n) != int(a["records"]):
                problems.append({"anchor": i, "problem": "record_count_changed", "seq": a["seq"]})
    return {"ok": bool(chain["ok"]) and not problems, "chain": chain, "anchors": len(anchors),
            "anchor_problems": problems,
            "last_anchor_seq": anchors[-1]["seq"] if anchors else None}


class Anchorer:
    """Background thread of a replica: anchors the head every ``interval`` seconds."""

    def __init__(self, store: SqlStore, *, path: str, key: bytes, source: str, interval: float = 60.0,
                 witness_url: str | None = None, witness_token: str | None = None) -> None:
        self.store, self.path, self.key, self.source = store, path, key, source
        self.interval, self.witness_url, self.witness_token = interval, witness_url, witness_token
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.anchored = 0
        self.errors = 0

    @classmethod
    def from_env(cls, store: SqlStore, source: str) -> "Anchorer | None":
        path = os.environ.get("UAO_AUDIT_ANCHOR_FILE")
        key_file = os.environ.get("UAO_AUDIT_ANCHOR_KEY_FILE")
        if not path or not key_file:
            return None
        token_file = os.environ.get("UAO_AUDIT_WITNESS_TOKEN_FILE")
        return cls(store, path=path, key=load_key(key_file), source=source,
                   interval=float(os.environ.get("UAO_AUDIT_ANCHOR_INTERVAL", "60")),
                   witness_url=os.environ.get("UAO_AUDIT_WITNESS_URL") or None,
                   witness_token=Path(token_file).read_text().strip() if token_file else None)

    def tick(self) -> dict[str, Any] | None:
        try:
            a = anchor_now(self.store, path=self.path, key=self.key, source=self.source,
                           witness_url=self.witness_url, witness_token=self.witness_token)
            if a:
                self.anchored += 1
            return a
        except Exception:
            self.errors += 1
            log.exception("audit anchoring failed")
            return None

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.wait(self.interval):
                self.tick()
        self._thread = threading.Thread(target=loop, name="audit-anchorer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.tick()                      # final anchor on clean shutdown


def main_audit_verify(argv: list[str] | None = None) -> int:
    """Offline auditor check: ``uao audit-verify --store URL --anchors FILE --key-file KEY``.

    Exit 0 when the chain and every anchor verify, 2 otherwise.
    """
    import argparse

    ap = argparse.ArgumentParser(prog="uao audit-verify")
    ap.add_argument("--store", required=True)
    ap.add_argument("--anchors", action="append", required=True, help="anchor file (repeatable: one per witness)")
    ap.add_argument("--key-file", required=True)
    args = ap.parse_args(argv)
    store = SqlStore(args.store)
    key = load_key(args.key_file)
    ok = True
    report: dict[str, Any] = {}
    for path in args.anchors:
        res = verify_with_anchors(store, read_anchors(path), key)
        report[path] = res
        ok = ok and res["ok"]
    print(json.dumps({"ok": ok, "files": report}, indent=2, default=str))
    store.close()
    return 0 if ok else 2
