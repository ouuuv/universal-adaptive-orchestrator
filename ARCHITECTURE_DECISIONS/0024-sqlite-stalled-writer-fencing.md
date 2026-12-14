# ADR-0024: fencing of frozen SQLite writers

- **Status:** accepted (2026-12-14). Amends ADR-0006 (store) and ADR-0007 (coordination). **Work IDs:** UAO-P06-101, UAO-P11-101.

## Context
CI run [49102202060](https://github.com/uooouy/universal-adaptive-orchestrator/actions/runs/49102202060) (`tests (py3.14)`,
commit `de2ac40`) failed in `test_multi_replica_crash_and_pause_failover_without_duplicates[sqlite]`: after `r1`
was SIGSTOPped, `r2` logged nothing for ~37 s and never took over the partitions; it recovered the instant `r1`
was resumed during teardown.

Root cause: on SQLite every write transaction (`BEGIN IMMEDIATE`) takes one database-wide write lock; in WAL mode
that is a POSIX `fcntl` lock on byte 120 of the `-shm` file. When the test froze `r1` *while it was inside a
fenced partition transaction* (a large fraction of a busy replica's time), SQLite could never release that lock —
the kernel drops POSIX locks only when the owning process exits. Every other replica blocked in
`busy_timeout`/retry loops and could neither renew nor take over partition leases. Fencing *safety* was intact (no
one could commit), but *liveness* depended on the frozen process. Whether the freeze lands inside a transaction is
timing-dependent, hence the flake (py3.12 and other runs passed).

PostgreSQL is not affected: `idle_in_transaction_session_timeout` and `lock_timeout` (set in `SqlStore._connect`)
make the server terminate a frozen session and roll its transaction back.

Rejected alternatives: longer timeouts (do not help: the lock is held until the freeze ends); giving up on
multi-process SQLite (it is the documented single-host mode and is exercised by CI); a lock-lease table (the SQLite
lock itself still cannot be revoked); sending SIGCONT to the frozen peer (does not model a VM freeze / stuck process
and hides the fault).

## Decision
SQLite gets the equivalent of the PostgreSQL server-side session timeout, implemented in
`src/uao/store/sqlite_fence.py` and started by every control-plane replica on a file-backed SQLite store:

- Each replica registers in `<db>.writers/<pid>-<starttime>.json` (pid, start time, boot id, PID namespace,
  replica id) and a dedicated thread refreshes a heartbeat every `stall/4`.
- A watchdog thread reads the WAL write-lock holder from `/proc/locks` (matching the `-shm` inode, byte 120).
  It deliberately never opens a descriptor on `-shm`: closing any descriptor of a file drops all POSIX locks the
  process holds on it, which would silently release the replica's own SQLite locks (a first F_GETLK-based draft
  did this and replicas died without a traceback in the full suite). It SIGKILLs the holder only
  if **all** hold: the same holder was observed for at least `stall` seconds; it is registered; boot id, PID
  namespace and process start time match (no PID reuse, no foreign namespace); and its heartbeat is older than
  `stall`. A frozen process cannot heartbeat and cannot release the lock, so these conditions identify a holder
  that was frozen for the whole window; a busy but live process keeps heartbeating and is never killed;
  unregistered holders (operator tools, backups) are only reported.
- The signal goes through a `pidfd` opened before the identity re-check (no PID-reuse race). SQLite discards the
  uncommitted WAL frames of the killed transaction. The event is logged as `fenced stalled SQLite writer ...`.
- `stall` defaults to `max(2 × partition_ttl, 5 s)`; `UAO_SQLITE_FENCE_STALL_SECONDS` overrides it and
  `UAO_SQLITE_FENCE=0` disables the fence (with a warning). Linux only; elsewhere it disables itself with a warning.
- A test-only fault point `stop_in_tx` (`UAO_ENABLE_FAULT_INJECTION=1`, `UAO_FAULT=stop_in_tx`,
  `UAO_FAULT_TRIGGER_FILE`) freezes a replica inside a fenced transaction so the case is reproducible on demand.

## Consequences
- A replica frozen while holding the SQLite write lock is terminated after ~`stall` seconds and the survivors take
  over (measured locally: ~5.4 s with `partition_ttl=1.5`). A replica frozen *outside* a transaction is unaffected
  and, when resumed, notices it lost its partitions, as before.
- Liveness on SQLite now has a bound but the bound is coarse (seconds); SQLite remains the **single-host** mode.
  The fence only works between processes on the same host and PID namespace, which is the only configuration in
  which SQLite file locking is valid anyway.
- Killing a peer is a deliberate STONITH-style action; it is restricted to registered UAO replicas of the same
  database and is visible in the logs. No audit-chain record is written for it (the lock holder blocks writes until
  it is gone) — a follow-up could append one after the takeover.
