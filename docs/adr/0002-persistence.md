# ADR-0002: SQLite with WAL for state, events and idempotency

- **Status:** accepted
- **Context:** UAO-DOC-03 §8 requires durable workflow state, an append-oriented
  event history and idempotency keys. The baseline has no measured load.
- **Decision:** use a single SQLite database in WAL mode. Workflow state, events,
  audit, artifacts, context snapshots, memory and idempotency live in separate
  tables with clear ownership.
- **Consequences:** zero operational dependencies and easy local testing.
  Concurrent writers are serialised by SQLite; a production deployment should
  move to PostgreSQL and an event bus behind the same repository boundary.
