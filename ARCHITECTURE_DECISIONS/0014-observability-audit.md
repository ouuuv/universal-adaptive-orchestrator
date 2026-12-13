# ADR-0014: Trace context, telemetry export and hash-chained audit

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P10-001, UAO-P10-101, UAO-P08-008, UAO-P08-104.

## Decision
- W3C `traceparent` is created at goal intake and propagated to plan, tasks,
  dispatch, workers, connectors and the OT gateway. Spans are stored in
  `uao_spans` and optionally exported as OTLP/HTTP JSON to
  `UAO_OTLP_ENDPOINT` (no SDK dependency required). `/metrics` exposes
  Prometheus text format.
- Audit trail `uao_audit_chain` is separate from logs/events: each record
  stores `prev_hash` and `hash = sha256(prev_hash || canonical(record))`.
  `uao admin audit-verify` and `GET /v1/audit/verify` detect modification,
  deletion or reordering. Anchoring the head hash externally (WORM storage)
  is documented as a deployment control.
