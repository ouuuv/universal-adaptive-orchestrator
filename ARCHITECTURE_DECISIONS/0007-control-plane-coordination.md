# ADR-0007: Control-plane authority via partition leases and fencing tokens

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P06-101, UAO-P02-002, UAO-P02-008.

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
  processes (`tests/dist/test_split_brain.py`).
- Takeover latency ≈ lease TTL (default 5 s, configurable).
- Cost: one extra row lock per coordinator transaction.
