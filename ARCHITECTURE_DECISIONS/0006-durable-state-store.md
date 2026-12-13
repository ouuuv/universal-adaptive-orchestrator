# ADR-0006: Durable state store — PostgreSQL for distributed deployments, SQLite for single node

- **Status:** accepted (2026-12-13). Amends ADR-0001/0002 (they remain valid for local/legacy mode).
- **Work IDs:** UAO-P03-101, UAO-P03-005, UAO-P06-005.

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
