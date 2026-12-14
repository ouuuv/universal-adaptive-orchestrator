"""Safety rules of the SQLite stalled-writer fence (ADR-0024), with real processes.

Each test spawns a real child process that takes the SQLite WAL write lock with
``BEGIN IMMEDIATE`` and then freezes itself with SIGSTOP (or keeps running), and
checks which of them the fence terminates.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from uao.store import sqlite_fence
from uao.store.sqlite_fence import StalledWriterFence, wal_write_lock_holder

pytestmark = pytest.mark.skipif(not sqlite_fence.supported(), reason="Linux /proc + pidfd required")

CHILD = r"""
import os, signal, sqlite3, sys, time
c = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=10)
c.execute("BEGIN IMMEDIATE")
c.execute("INSERT INTO t VALUES ('uncommitted')")
print("locked", flush=True)
if sys.argv[2] == "freeze":
    os.kill(os.getpid(), signal.SIGSTOP)
time.sleep(60)
"""


@pytest.fixture
def db(tmp_path) -> str:
    path = str(tmp_path / "f.db")
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (v TEXT)")
    c.close()
    return path


def _hold(db: str, mode: str) -> subprocess.Popen:
    p = subprocess.Popen([sys.executable, "-c", CHILD, db, mode], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "locked"
    deadline = time.monotonic() + 5
    while wal_write_lock_holder(db) != p.pid:
        assert time.monotonic() < deadline, "child does not hold the write lock"
        time.sleep(0.02)
    return p


def _register(fence: StalledWriterFence, pid: int, *, heartbeat: float, **override) -> None:
    body = {"pid": pid, "start_ticks": sqlite_fence.process_start_ticks(pid), "boot_id": fence.identity["boot_id"],
            "pidns": fence.identity["pidns"], "host": fence.identity["host"], "replica_id": f"child-{pid}",
            "heartbeat": heartbeat, **override}
    fence.registry.mkdir(parents=True, exist_ok=True)
    (fence.registry / f"{pid}-{body['start_ticks']}.json").write_text(json.dumps(body))


def _observe(fence: StalledWriterFence, seconds: float) -> int | None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        fenced = fence.check_once()
        if fenced:
            return fenced
        time.sleep(0.1)
    return None


def _cleanup(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.send_signal(signal.SIGCONT)
        p.kill()
    p.wait(10)


def test_holder_is_reported_from_proc_locks(db):
    p = _hold(db, "freeze")
    try:
        assert wal_write_lock_holder(db) == p.pid
        assert sqlite_fence.process_state(p.pid) == "T"
    finally:
        _cleanup(p)
    assert wal_write_lock_holder(db) is None


PROBE_WRITER = r"""
import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=0)
try:
    c.execute("BEGIN IMMEDIATE")
    print("acquired")
except sqlite3.OperationalError as exc:
    print("blocked:", exc)
"""


def test_probe_does_not_release_the_callers_own_sqlite_locks(db):
    """Regression: an F_GETLK probe that open()ed and close()d ``-shm`` dropped *all* POSIX
    locks of the calling replica on that file (close() semantics), silently releasing its own
    SQLite write/DMS locks; replicas then died without a traceback in the full suite."""
    own = sqlite3.connect(db, isolation_level=None, timeout=1)
    try:
        own.execute("BEGIN IMMEDIATE")
        own.execute("INSERT INTO t VALUES ('mine')")
        for _ in range(5):
            assert wal_write_lock_holder(db) is None  # our own lock is never reported
        fence = StalledWriterFence(db, stall_seconds=1.0)
        for _ in range(5):
            assert fence.check_once() is None
        out = subprocess.run([sys.executable, "-c", PROBE_WRITER, db], capture_output=True, text=True, timeout=20)
        assert out.stdout.strip().startswith("blocked:"), out.stdout + out.stderr
        own.execute("COMMIT")
    finally:
        own.close()


def test_frozen_registered_holder_is_fenced_and_its_tx_rolled_back(db):
    fence = StalledWriterFence(db, stall_seconds=1.0)
    p = _hold(db, "freeze")
    try:
        _register(fence, p.pid, heartbeat=time.time() - 10)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            sqlite3.connect(db, isolation_level=None, timeout=0.2).execute("BEGIN IMMEDIATE")
        assert _observe(fence, 3.0) == p.pid
        assert p.wait(5) == -signal.SIGKILL
        assert not list(fence.registry.glob(f"{p.pid}-*.json"))  # registration cleared
    finally:
        _cleanup(p)
    c = sqlite3.connect(db, isolation_level=None, timeout=2)
    c.execute("BEGIN IMMEDIATE")
    c.execute("INSERT INTO t VALUES ('after')")
    c.execute("COMMIT")
    assert [r[0] for r in c.execute("SELECT v FROM t")] == ["after"]  # the frozen writer's row never landed


def test_unregistered_holder_is_never_fenced(db):
    fence = StalledWriterFence(db, stall_seconds=1.0)
    p = _hold(db, "freeze")
    try:
        assert _observe(fence, 2.0) is None
        assert p.poll() is None and fence.stats["unregistered_holders"] == 1
    finally:
        _cleanup(p)


def test_heartbeating_holder_is_busy_not_frozen(db):
    fence = StalledWriterFence(db, stall_seconds=1.0)
    p = _hold(db, "run")
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            _register(fence, p.pid, heartbeat=time.time())  # the child keeps heartbeating
            assert fence.check_once() is None
            time.sleep(0.1)
        assert p.poll() is None
    finally:
        _cleanup(p)


@pytest.mark.parametrize("field", ["start_ticks", "boot_id", "pidns"])
def test_identity_mismatch_is_never_fenced(db, field):
    """A stale registration whose PID was reused (or from another boot / PID namespace) is ignored."""
    fence = StalledWriterFence(db, stall_seconds=1.0)
    p = _hold(db, "freeze")
    try:
        _register(fence, p.pid, heartbeat=time.time() - 10, **{field: "someone-else"})
        assert _observe(fence, 2.0) is None
        assert p.poll() is None
    finally:
        _cleanup(p)


def test_lock_must_be_held_for_the_whole_stall_window(db):
    fence = StalledWriterFence(db, stall_seconds=3.0)
    p = _hold(db, "freeze")
    try:
        _register(fence, p.pid, heartbeat=time.time() - 10)
        assert _observe(fence, 1.5) is None  # silent but not yet stalled for 3s
        assert p.poll() is None
    finally:
        _cleanup(p)


def test_own_lock_is_ignored_and_fence_lifecycle(db):
    fence = StalledWriterFence(db, stall_seconds=1.0, label={"replica_id": "me"}).start()
    try:
        entry = json.loads(fence.entry.read_text())
        assert entry["pid"] == os.getpid() and entry["replica_id"] == "me"
        c = sqlite3.connect(db, isolation_level=None)
        c.execute("BEGIN IMMEDIATE")
        assert wal_write_lock_holder(db) is None  # POSIX locks: our own lock is invisible to us
        c.execute("ROLLBACK")
    finally:
        fence.stop()
    assert not Path(fence.entry).exists()


def test_fence_disabled_by_env(monkeypatch, tmp_path):
    from uao.store import SqlStore

    monkeypatch.setenv("UAO_SQLITE_FENCE", "0")
    assert sqlite_fence.fence_from_env(SqlStore(f"sqlite:///{tmp_path}/x.db"), partition_ttl=1.0) is None
    monkeypatch.setenv("UAO_SQLITE_FENCE", "1")
    monkeypatch.setenv("UAO_SQLITE_FENCE_STALL_SECONDS", "7")
    f = sqlite_fence.fence_from_env(SqlStore(f"sqlite:///{tmp_path}/x.db"), partition_ttl=1.0)
    try:
        assert f is not None and f.stall_seconds == 7.0
    finally:
        f.stop()
    assert sqlite_fence.fence_from_env(SqlStore("sqlite:///:memory:"), partition_ttl=1.0) is None
