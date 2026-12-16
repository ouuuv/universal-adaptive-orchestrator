# ADR-0008: Transactional outbox/inbox and DB-backed dispatch queue

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P03-006, UAO-P06-104, UAO-P06-007.
- **Owner approval:** approved by the owner on 2026-12-16 (CR-0006 / D-1, decision A-2), with this explicit scope: A DB-backed outbox/inbox/dispatch as the initial internal bus. This approval does **not** close UAO-P03-006: a consumption test and actually applying the message effect are still required. Record: `roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md`. Approval of the ADR does not close any work item.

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

## Implementation notes (Phase 1, 2026-12-13)
- Code: `src/uao/distributed/outbox.py`, outbox rows written by the
  coordinator in the same transaction as state changes, keyed by
  `partition_id`; only the current partition owner publishes them.
- Per-`ordering_key` ordering: a key whose oldest unpublished message is not
  yet delivered blocks later messages of the same key (head-of-line per key).
- `UAO_OUTBOX_WEBHOOKS` (comma-separated URLs, egress-checked) and
  `UAO_OUTBOX_MAX_ATTEMPTS` (default 8); backoff `min(60, 0.2·2^n)` with jitter.
  A dead-lettered message unblocks its key; replay re-enqueues it.
- Back-pressure as implemented: global `UAO_MAX_QUEUE_DEPTH` plus per-tenant
  `max_active_workflows` (HTTP 429) and `max_inflight_tasks` (coordinator stops
  enqueueing). Per-pool depth limits are **not implemented yet**. The full set of
  quotas, budgets and resource limits is in ADR-0029.
- Tests: `test_outbox_ordering_retry_and_dead_letter`, `test_inbox_deduplicates`,
  `test_outbox_webhook_retries_then_dlq_and_replay`, `test_backpressure_returns_429`.
