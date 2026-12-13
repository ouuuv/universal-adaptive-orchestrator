# ADR-0009: Pull-based worker protocol, lease tokens and effect ledger

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P06-102, UAO-P06-103, UAO-P06-105, UAO-P06-106.

## Decision
- Workers are separate OS processes (`uao worker run`) that may run on any host
  that can reach the control-plane API over HTTP(S). They **pull** work, so no
  inbound connectivity to sites/factories is required.
- Enrolment: an admin creates a single-use enrolment token (stored hashed);
  the worker exchanges it for a node credential (random 256-bit secret,
  stored hashed) bound to tenant scope, pool, site and trust level.
- Claim → lease: a claim returns a `lease_token` and `lease_until`. Heartbeats
  extend all leases of the node. Reports carry the token; reports with a stale
  token are stored for audit but never applied.
- Lease expiry: the partition owner reclaims the task. Idempotent operations are
  re-queued. For non-idempotent operations the **effect ledger** decides:
  `APPLIED` → reuse the recorded result (no second effect); `PENDING` (outcome
  unknown) → call the connector's reconcile/get_status if declared, otherwise
  the task moves to `NEEDS_RECONCILIATION` and a human task is created.
- Pools/sites/labels/trust/architecture are matched at claim time.
- Drain: draining nodes receive no new claims; deregistration is audited.
- Disconnection: tasks declare `offline_policy` = `safe_stop` (default; the
  worker stops when it cannot renew before `lease_until`) or
  `store_and_forward` (worker keeps executing site-local work, spools reports
  to a local SQLite spool and forwards them on reconnect; the control plane
  extends the lease to `offline_grace_seconds` for such tasks).
- Transport security: TLS termination/mTLS via reverse proxy is documented;
  multi-host deployment is an **untested gate** in this environment.

## Alternatives
Push (control plane calls workers): requires inbound reachability into sites;
rejected for OT/edge. gRPC streaming: lower latency; deferred until measured.
