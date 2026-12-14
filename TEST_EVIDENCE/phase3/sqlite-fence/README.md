# SQLite stalled-writer fence (ADR-0024) — test evidence

Fix for the flaky `tests (py3.14)` failure on `main` at `de2ac40`:
`tests/distributed/test_cluster_processes.py::test_multi_replica_crash_and_pause_failover_without_duplicates[sqlite]`
([run 49102202060](https://github.com/uooouy/universal-adaptive-orchestrator/actions/runs/49102202060)),
"timeout waiting for r2 takes all partitions".

## Root cause
`SqlStore` on SQLite fences each partition transaction with `BEGIN IMMEDIATE`, which takes the
database-wide WAL write lock (POSIX `fcntl` lock on byte 120 of `<db>-shm`). In the failing run `r1`
was SIGSTOPped **while inside** such a transaction. The kernel releases POSIX locks only when the
holder exits, so a frozen holder never releases it: every write of `r2` failed with
`database is locked` (CI log: no line from `r2` for ~37 s, recovery only when the test resumed `r1`
at teardown). Whether `r1` was frozen inside or outside a transaction is timing-dependent, hence
the flake. PostgreSQL is not affected: `idle_in_transaction_session_timeout`/`lock_timeout` in
`SqlStore._connect` make the server abort the frozen session.

## Fix
`src/uao/store/sqlite_fence.py`: registered replicas heartbeat; a watchdog SIGKILLs (via pidfd) the
WAL write-lock holder only if it is registered, its identity (boot id, PID namespace, start time)
matches, it held the lock for the whole stall window and its heartbeat is stale. SQLite discards the
killed process's uncommitted WAL frames. The lock holder is read from `/proc/locks`: the probe never
opens a descriptor on `-shm`, because `close()` of any descriptor drops all POSIX locks of the
calling process on that file (a first F_GETLK draft did this and replicas died without traceback in
the full suite; see below).

## Environment
Linux 6.1, 2 vCPU, ~7 GB RAM, **one host** shared with other workloads (timings are not performance
measurements). Python 3.14 and 3.12, SQLite 3.53.1. No local PostgreSQL: the `[postgresql]` variant
of the new regression test runs only in CI job `distributed-postgres`.

## Results (local)
| Check | Before fix (`de2ac40`) | After fix |
|---|---|---|
| `test_replica_frozen_inside_write_tx_does_not_starve_survivors[sqlite]` (new; deterministic freeze inside the tx via test-only fault injection) | **fails**: `timeout waiting for r0 takes over all partitions while r1 is frozen` (same signature as CI); also fails with the fence disabled (`UAO_SQLITE_FENCE=0`) | final code: 8/8 py3.14 + 8/8 py3.12, takeover 5.1–5.8 s (stall window 5 s); earlier F_GETLK draft: 20/20 + 10/10 |
| `test_multi_replica_crash_and_pause_failover_without_duplicates[sqlite]` (original) | flaky in CI | final code: 8/8 py3.14 + 8/8 py3.12; earlier draft: 10/10 py3.14 under CPU stress + 5/5 py3.12 |
| `tests/distributed/test_sqlite_fence.py` (11 safety-rule tests with real processes) | n/a | 11/11 on both versions |
| Full suite py3.14, 2 consecutive runs (final code) | — | all pass except the 6 bubblewrap tests below |

The 6 `tests/security/test_sandbox.py` failures (`bwrap: execvp <venv>/bin/python: No such file or
directory`) happen identically on unmodified `main`: the venv lives in a directory this sandbox does
not expose inside bubblewrap. They are an artefact of this local environment; CI installs bubblewrap
and runs them with `UAO_REQUIRE_SANDBOX=1`.

### Probe regression (found during validation)
With the first F_GETLK-based probe, 2 of 3 full-suite runs lost the single replica of an unrelated
test (`test_site_partition_*`, `test_worker_kill_*`) right after it acquired its partitions, with no
traceback; the same tests passed in isolation and on `main`. A standalone check showed that after the
old probe ran in the process holding `BEGIN IMMEDIATE`, a second process could acquire the write lock
as well (`before: blocked: database is locked` → `after old probe: acquired`), i.e. the probe released
the caller's own SQLite locks. `test_probe_does_not_release_the_callers_own_sqlite_locks` pins this.

## Commands
```
PYTHONPATH=src python -m pytest -s -p no:cacheprovider tests/distributed/test_cluster_processes.py -k "frozen_inside_write_tx and sqlite"
PYTHONPATH=src python -m pytest -s -p no:cacheprovider tests/distributed/test_cluster_processes.py -k "crash_and_pause and sqlite"
UAO_SQLITE_FENCE=0 PYTHONPATH=src python -m pytest -p no:cacheprovider tests/distributed/test_cluster_processes.py -k "frozen_inside_write_tx and sqlite"   # red: fence is required
PYTHONPATH=src python -m pytest -p no:cacheprovider tests/distributed/test_sqlite_fence.py
PYTHONPATH=src python -m pytest -rf -p no:cacheprovider tests
```

## Limits
- Single host only. SQLite is supported for one host; the fence relies on `/proc` and the same PID
  namespace/boot. Multi-host failover remains **UNTESTED_GATE** (no VMs/Docker in this sandbox).
- The fence turns a frozen SQLite writer into a crash after ~`max(2 × partition_ttl, 5 s)`; it does
  not help if the frozen holder is an unregistered process (only logged).
