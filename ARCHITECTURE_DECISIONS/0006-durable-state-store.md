# ADR-0006: Durable state store — PostgreSQL for distributed deployments, SQLite for single node

- **Status:** accepted (2026-12-13). Amends ADR-0001/0002 (they remain valid for local/legacy mode).
- **Work IDs:** UAO-P03-101, UAO-P03-005, UAO-P06-005.
- **Owner approval:** pending. "accepted" above was recorded by the implementing agent, not by the owner. CR-0006 decision D-2 (2026-12-16) makes the soft dependency `UAO-P03-101 → UAO-P02-101` conditional on the owner approving this ADR explicitly; that approval is not recorded yet, so the condition in `roadmap/active_changes.yaml` (`CR-0006-E2`) stays open.

## Context
Mandate A-6(ج) forbids process memory or a local SQLite file as the only state
source in a distributed deployment. The state store must hold workflow, task,
attempt, event, result, approval and idempotency records, support migrations,
schema versions, backup and restore, and serialise ownership decisions.

## Options
| Option | Pros | Cons |
|---|---|---|
| **PostgreSQL** (chosen for distributed) | Mature, ACID, row locks, `FOR UPDATE SKIP LOCKED` for queues, streaming replication, PITR, managed offerings everywhere incl. on-prem | One more service to operate; single-primary write path |
| SQLite (chosen for single node/dev) | Zero ops, file backup API | Single host only; not acceptable as distributed source of truth |
| CockroachDB / Yugabyte | Multi-region writes | Operational and licence complexity; not needed before measured need |
| Temporal / Cadence | Durable execution out of the box | Large dependency, its own persistence and ops; business rules would move into its SDK model; evaluated as a future backend |
| etcd / Consul as state | Strong consistency | Not designed for large workflow payloads |

## Decision
One repository layer (`uao.store`) with a dialect abstraction. URLs:
`sqlite:///path.db` (single node, tests) and `postgresql://...` (distributed).
All distributed-runtime tables are created by numbered migrations
(`uao.store.migrations`) recorded in `uao_schema_migrations`. "Down" migrations
never drop data: they rename tables to `<name>__retired_<version>`.

## Consequences
- Scaling: vertical primary + read replicas; partitions (ADR-0007) keep hot
  rows disjoint. Sharding by tenant is possible later because every row has
  `tenant_id` and `partition_id`.
- Security: TLS (`sslmode=verify-full`) and encryption at rest are deployment
  responsibilities and are documented in the runbook; untested here.
- Cost: one managed PostgreSQL instance minimum for HA deployments.
- Operations: backup via `uao admin backup` (logical, portable, checksummed)
  and native `pg_dump`/PITR. CI runs the distributed suite on PostgreSQL 16.

## Implementation notes (Phase 1, 2026-12-13)
- Code: `src/uao/store/sql.py` (`SqlStore`), `src/uao/store/migrations.py` (M1
  `distributed_runtime_core`, 25 tables). SQLite uses WAL + `BEGIN IMMEDIATE`
  (single writer); PostgreSQL uses psycopg 3 with explicit transactions,
  `FOR UPDATE [SKIP LOCKED]`, `idle_in_transaction_session_timeout`
  (`UAO_PG_IDLE_TX_TIMEOUT_MS`, default 10 s) and `lock_timeout`
  (`UAO_PG_LOCK_TIMEOUT_MS`, default 5 s) so a frozen replica cannot hold
  partition row locks indefinitely.
- Migrations take a PostgreSQL advisory lock so concurrent replicas cannot
  double-apply; applied migrations are checksummed and a mismatch aborts start-up.
- Rollback renames tables to `<name>__retired_v<N>`; re-applying renames them
  back (data preserved). Tested: `tests/distributed/test_core_inproc.py::test_migrations_are_versioned_reversible_and_non_destructive`.
- Backup is a logical, checksummed gzip JSONL export (`uao dist backup`);
  restore only into an empty store, cross-dialect (SQLite → PostgreSQL and back)
  tested in `test_backup_restore_roundtrip`. RPO/RTO drill: **not measured yet** (Phase 3).
- The CLI command is `uao dist backup|restore|migrate|schema --store URL`
  (not `uao admin backup` as first written above).
- SQLite is supported for single-host development and tests only; the
  multi-replica tests also run on SQLite because WAL + `BEGIN IMMEDIATE` gives
  serialisable writes on one host, but production multi-host use requires PostgreSQL.
