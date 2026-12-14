"""Fencing of stalled SQLite writers (ADR-0024).

Why this exists
---------------
On SQLite every write transaction (``BEGIN IMMEDIATE``) takes one database-wide
write lock -- in WAL mode a POSIX ``fcntl`` lock on byte 120 of the ``-shm``
file. If the process holding it is *frozen* (SIGSTOP, VM freeze, debugger,
cgroup freezer) SQLite never releases the lock: the kernel only drops POSIX locks
when the owning process exits. Every other replica sharing the file then blocks
in ``busy_timeout`` / retry loops and cannot renew or take over partition
leases, so a single frozen replica stalls the whole SQLite cluster (CI run
49102202060: ``r2`` could not take over while ``r1`` was SIGSTOPped inside a
fenced partition transaction).

PostgreSQL does not have this failure mode for us: row locks of a frozen
session are bounded by ``idle_in_transaction_session_timeout`` and
``lock_timeout`` (see :meth:`SqlStore._connect`), the server terminates the
session and rolls its transaction back. SQLite has no server, so this module is
the SQLite counterpart: the *frozen* lock holder is terminated (SIGKILL) and
SQLite rolls back its uncommitted transaction on the next open (WAL frames of an
uncommitted transaction are never visible).

Safety rules (all must hold before a process is killed)
-------------------------------------------------------
1. The WAL write lock is held by a process ``P`` other than ourselves, as
   reported by ``/proc/locks`` for the ``-shm`` file, in every observation spanning
   at least ``stall_seconds``.
2. ``P`` registered itself in this database's writer registry
   (``<db>.writers/``): unregistered processes (operator tools, backups,
   tests) are never killed, only reported.
3. The registration matches ``P`` exactly: same boot id, same PID namespace,
   same process start time (guards against PID reuse and foreign namespaces).
4. ``P``'s liveness heartbeat -- written by a dedicated thread every
   ``stall_seconds / 4`` -- is older than ``stall_seconds``. A process that is
   merely busy keeps heartbeating and is never killed; a frozen process cannot
   heartbeat (SIGSTOP stops all its threads), and a frozen process cannot
   release the lock, so rules 1 and 4 together identify a lock holder that has
   been frozen for the whole window.
5. The signal is sent through a pidfd opened *before* the identity re-check,
   so it cannot hit a recycled PID.

Linux only (``/proc/locks``, ``/proc/<pid>/stat``, pidfd). The probe never opens a
descriptor on ``-shm`` (closing one would drop our own SQLite POSIX locks). On other platforms the
fence disables itself with a warning and the old behaviour remains.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("uao.store.fence")

# unix VFS: shared-memory locks start at UNIX_SHM_BASE = 120; slot 0 is WAL_WRITE_LOCK.
WAL_WRITE_LOCK_OFFSET = 120


def wal_write_lock_holder(db_path: str) -> int | None:
    """PID of the process holding the SQLite WAL write lock, or ``None``.

    Read from ``/proc/locks`` on purpose: the probe must never open (and later
    close) a file descriptor on ``<db>-shm``, because closing *any* descriptor
    of a file drops *all* POSIX locks the calling process holds on it. An
    earlier F_GETLK-based probe did exactly that and silently released this
    replica's own SQLite shm locks (including the DMS lock), so another
    connection could re-initialise the wal-index under our mmap (observed as
    replicas dying without a traceback in the full suite). Our own locks are
    never reported as a holder.
    """
    try:
        st = os.stat(db_path + "-shm")
    except FileNotFoundError:
        return None
    me = os.getpid()
    for holder, lo, hi in _posix_write_locks(st.st_dev, st.st_ino):
        if lo <= WAL_WRITE_LOCK_OFFSET and (hi == "EOF" or WAL_WRITE_LOCK_OFFSET <= int(hi)):
            if holder > 0 and holder != me:  # 0: holder outside our PID namespace
                return holder
    return None


def _posix_write_locks(dev: int, ino: int):
    """Yield (pid, start, end) of granted POSIX WRITE locks on (dev, ino)."""
    key = f"{os.major(dev):02x}:{os.minor(dev):02x}:{ino}"
    try:
        with open("/proc/locks", encoding="ascii", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for line in lines:
        parts = line.split()
        # "1: POSIX  ADVISORY  WRITE 1234 08:01:5678 120 120"; blocked waiters carry "->".
        if len(parts) < 8 or parts[1] != "POSIX" or parts[3] != "WRITE":
            continue
        if parts[5].lower() != key:
            continue
        try:
            yield int(parts[4]), int(parts[6]), parts[7]
        except ValueError:
            continue


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def process_start_ticks(pid: int) -> str | None:
    stat = _read(f"/proc/{pid}/stat")
    if not stat:
        return None
    return stat.rsplit(")", 1)[1].split()[19]  # field 22 (starttime), counted after the comm field


def process_state(pid: int) -> str:
    stat = _read(f"/proc/{pid}/stat")
    return stat.rsplit(")", 1)[1].split()[0] if stat else "?"


def _pidns() -> str:
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return ""


def supported() -> bool:
    return (os.path.exists("/proc/self/stat") and os.path.exists("/proc/locks") and hasattr(os, "pidfd_open")
            and hasattr(signal, "pidfd_send_signal"))


class StalledWriterFence:
    """Registers this process as a writer of ``db_path`` and fences frozen peers."""

    def __init__(self, db_path: str, *, stall_seconds: float, label: dict[str, Any] | None = None) -> None:
        self.db_path = db_path
        self.stall_seconds = max(1.0, float(stall_seconds))
        self.heartbeat_every = self.stall_seconds / 4
        self.check_every = min(0.5, self.stall_seconds / 4)
        self.registry = Path(db_path + ".writers")
        self.label = dict(label or {})
        self.pid = os.getpid()
        self.identity = {"pid": self.pid, "start_ticks": process_start_ticks(self.pid),
                         "boot_id": _read("/proc/sys/kernel/random/boot_id"), "pidns": _pidns(),
                         "host": socket.gethostname()}
        self.entry = self.registry / f"{self.pid}-{self.identity['start_ticks']}.json"
        self.stats = {"fenced": 0, "unregistered_holders": 0, "checks": 0}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._first_seen: dict[int, float] = {}
        self._reported: set[int] = set()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "StalledWriterFence":
        self.registry.mkdir(parents=True, exist_ok=True)
        self._heartbeat()
        for name, fn in (("heartbeat", self._heartbeat_loop), ("watch", self._watch_loop)):
            t = threading.Thread(target=fn, name=f"sqlite-fence-{name}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("SQLite stalled-writer fence active for %s (stall=%.1fs)", self.db_path, self.stall_seconds)
        return self

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=5)
        try:
            self.entry.unlink()
        except FileNotFoundError:
            pass

    # ------------------------------------------------------------------ heartbeat
    def _heartbeat(self) -> None:
        body = dict(self.identity, **self.label, heartbeat=time.time())
        tmp = self.entry.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, sort_keys=True))
        os.replace(tmp, self.entry)

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self.heartbeat_every):
            try:
                self._heartbeat()
            except OSError:  # pragma: no cover - registry dir removed underneath us
                log.exception("fence heartbeat failed")

    # ------------------------------------------------------------------ watchdog
    def _watch_loop(self) -> None:
        while not self._stop.wait(self.check_every):
            try:
                self.check_once()
            except Exception:  # pragma: no cover - never let the watchdog die
                log.exception("stalled-writer check failed")

    def _registration(self, pid: int) -> dict | None:
        for path in self.registry.glob(f"{pid}-*.json"):
            try:
                return json.loads(path.read_text())
            except (OSError, ValueError):
                continue
        return None

    def check_once(self) -> int | None:
        """One observation. Returns the PID that was fenced, if any."""
        self.stats["checks"] += 1
        mono = time.monotonic()
        holder = wal_write_lock_holder(self.db_path)
        if holder is None or holder == self.pid:
            self._first_seen.clear()
            return None
        for other in [p for p in self._first_seen if p != holder]:
            self._first_seen.pop(other)
        first = self._first_seen.setdefault(holder, mono)
        held_for = mono - first
        if held_for < self.stall_seconds:
            return None
        reg = self._registration(holder)
        if reg is None:
            if holder not in self._reported:
                self._reported.add(holder)
                self.stats["unregistered_holders"] += 1
                log.warning("SQLite write lock held for %.1fs by unregistered pid %s (state %s); not fencing",
                            held_for, holder, process_state(holder))
            return None
        silent_for = time.time() - float(reg.get("heartbeat", 0))
        if silent_for < self.stall_seconds:
            return None  # alive and heartbeating: busy, not frozen
        for key in ("boot_id", "pidns"):
            if reg.get(key) != self.identity[key]:
                return None
        try:
            pidfd = os.pidfd_open(holder)
        except OSError:
            return None  # already gone
        try:
            if process_start_ticks(holder) != reg.get("start_ticks"):
                return None  # PID was reused
            state = process_state(holder)
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        finally:
            os.close(pidfd)
        self.stats["fenced"] += 1
        self._first_seen.pop(holder, None)
        log.warning("fenced stalled SQLite writer pid=%s replica_id=%s state=%s: held the write lock for %.1fs"
                    " without a heartbeat for %.1fs (stall=%.1fs); its uncommitted transaction is rolled back",
                    holder, reg.get("replica_id", "?"), state, held_for, silent_for, self.stall_seconds)
        for path in self.registry.glob(f"{holder}-*.json"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        return holder


def fence_from_env(store: Any, *, partition_ttl: float, label: dict[str, Any] | None = None
                   ) -> StalledWriterFence | None:
    """Start a fence for a file-backed SQLite store unless disabled (``UAO_SQLITE_FENCE=0``)."""
    if getattr(store, "dialect", "") != "sqlite" or store.path == ":memory:":
        return None
    if os.environ.get("UAO_SQLITE_FENCE", "1") == "0":
        log.warning("SQLite stalled-writer fence disabled (UAO_SQLITE_FENCE=0): a frozen replica holding the"
                    " write lock will stall every other replica")
        return None
    if not supported():
        log.warning("SQLite stalled-writer fence unsupported on this platform; a frozen lock holder will stall"
                    " other replicas")
        return None
    try:
        stall = float(os.environ.get("UAO_SQLITE_FENCE_STALL_SECONDS", "0")) or max(2 * partition_ttl, 5.0)
    except ValueError:
        stall = max(2 * partition_ttl, 5.0)
    return StalledWriterFence(os.path.abspath(store.path), stall_seconds=stall, label=label).start()
