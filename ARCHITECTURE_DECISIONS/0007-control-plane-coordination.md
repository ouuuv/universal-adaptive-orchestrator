# ADR-0007: Control-plane authority via partition leases and fencing tokens

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P06-101, UAO-P02-002, UAO-P02-008.
- **Owner approval:** approved by the owner on 2026-12-16 (CR-0006 / D-1, decision A-2), with this explicit scope: Partition leases and fencing to prevent split-brain. Per A-4, fencing is **not** a substitute for optimistic concurrency: UAO-P02-008 still needs `expected_version` (or an equivalent atomic check) implemented and tested. Record: `roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md`. Approval of the ADR does not close any work item.

## Context
The core must be one *logical* authority while running on several replicas.
Running several API processes over a shared database is not enough: two
replicas could both promote, retry or finalise the same workflow (split brain).

## Options
| Option | Notes |
|---|---|
| Single global leader (lease) | Simple, but one replica does all coordination; no horizontal scaling |
| **Partitioned ownership with leases + fencing epochs** (chosen) | Workflows hash to `P` partitions; each partition has exactly one owner at a time; scales coordination horizontally |
| Raft inside UAO (e.g. pysyncobj) | Correct but adds a second consensus system beside the database |
| External etcd/ZooKeeper leases | Valid; fencing still needs to be checked at the data store, so it adds infra without removing the check |

## Decision
- Table `uao_partitions(partition_id, owner_id, epoch, lease_until)`.
- Acquire/renew is a conditional update under a row lock: a replica may take a
  partition only if it is unowned or its lease expired; every takeover
  increments `epoch` (the fencing token).
- **Every** coordinator mutation of workflow/task state runs in one
  transaction that first locks the partition row (`SELECT ... FOR UPDATE` on
  PostgreSQL, `BEGIN IMMEDIATE` on SQLite) and verifies
  `owner_id == me AND epoch == my_epoch`. Otherwise the transaction aborts
  with `FencingError` and nothing is written. Safety therefore does not depend
  on clock synchronisation; clocks only affect liveness (takeover delay).
- API replicas never mutate workflow state directly: they append commands
  (`uao_commands`) and worker reports (`uao_reports`) which the partition owner
  applies.
- Fair share: a replica stops acquiring when it owns `ceil(P / live_replicas)`.

## Consequences
- Split brain is prevented at the storage layer and is tested with multiple OS
  processes (`tests/distributed/test_split_brain.py`).
- Takeover latency ≈ lease TTL (default 5 s, configurable).
- Cost: one extra row lock per coordinator transaction.

## Implementation notes (Phase 1, 2026-12-13)
- Code: `src/uao/distributed/coordinator.py`. The fencing error class is
  `uao.distributed.common.Fenced` (named `FencingError` above).
- `fence()` re-reads the partition row under `FOR UPDATE` at the start of every
  coordinator transaction and requires `owner_id == me AND epoch == mine AND
  lease_until >= now`. A takeover updates the same row, so it serialises with
  any in-flight transaction of the old owner; once committed, every later
  transaction of the old owner aborts.
- **Clock assumption.** Safety (no two owners committing for one partition)
  does not depend on clocks: it depends only on the epoch check under the row
  lock. Wall-clock skew between replicas only changes *when* a lease is
  considered expired (liveness). The local deadline (`0.8 × TTL`, monotonic
  clock) makes a replica stop working on a partition before its lease can
  expire in the store, reducing wasted work after GC pauses.
- Work done by a stale owner *outside* the store (e.g. publishing an outbox
  message) can still happen once; consumers therefore deduplicate by
  `message_id` (ADR-0008). This is at-least-once, not exactly-once.
- Tests (multiple OS processes, SQLite and PostgreSQL):
  `tests/distributed/test_cluster_processes.py::test_multi_replica_crash_and_pause_failover_without_duplicates`
  (kill -9 of one replica, SIGSTOP of another beyond the TTL, then SIGCONT),
  `tests/distributed/test_core_inproc.py::test_partition_ownership_and_fencing_rejects_stale_owner`,
  `test_concurrent_coordinators_never_commit_with_two_owners` (3 coordinators,
  forced lease expiries, every committed decision tagged with epoch/owner and
  checked for a single owner per epoch and monotonic epochs).
  The file `tests/distributed/test_split_brain.py` named above was not created; the
  tests above replace it.
