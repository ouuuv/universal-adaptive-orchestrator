# ADR-0008: Transactional outbox/inbox and DB-backed dispatch queue

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P03-006, UAO-P06-104, UAO-P06-007.

## Context
Events must not be lost between committing state and publishing. Delivery is
at-least-once; consumers must deduplicate. Unprocessable messages need a DLQ.
No broker is available in the build environment; a broker must remain optional.

## Options
| Option | Notes |
|---|---|
| **Outbox table + relay + inbox dedupe** (chosen) | Atomic with state; works on SQLite and PostgreSQL; broker adapters can be added behind the relay |
| Kafka / NATS JetStream / RabbitMQ as primary | Higher throughput; needs dual-write protection anyway (outbox) |
| CDC (Debezium) | Heavy for the first release |

## Decision
- State changes and `uao_outbox` rows are written in the same transaction.
- The relay publishes outbox rows to registered sinks (HTTP webhook sink,
  in-database `uao_inbox` consumers) with retry + exponential backoff; after
  `max_attempts` the message goes to `uao_dead_letters` with the last error.
- Consumers record `(consumer, message_id)` in `uao_inbox` (unique) before
  applying; duplicates are acknowledged and skipped.
- Ordering is guaranteed per `ordering_key` (workflow id) by the relay.
- The task dispatch queue is `uao_dispatch` claimed with
  `FOR UPDATE SKIP LOCKED` (PostgreSQL) or `BEGIN IMMEDIATE` (SQLite).
- Back-pressure: per-pool queue depth limits and per-tenant concurrency quotas
  stop the coordinator from enqueueing more work.
- No exactly-once claim end-to-end; external effects rely on the effect ledger (ADR-0009).
