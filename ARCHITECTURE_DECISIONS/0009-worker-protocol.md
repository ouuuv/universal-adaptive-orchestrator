# ADR-0009: Pull-based worker protocol, lease tokens and effect ledger

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P06-102, UAO-P06-103, UAO-P06-105, UAO-P06-106.
- **Owner approval:** approved by the owner on 2026-12-16 (CR-0006 / D-1, decision A-2), with this explicit scope: Pull workers, leases and the effect ledger. Record: `roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md`. Approval of the ADR does not close any work item.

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
- A claimed item includes `resources` when the step declared a CPU/RAM demand. The worker hands it to the
  connector, and the sandbox applies it as the memory rlimit (ADR-0029).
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

## Implementation notes (Phase 1, 2026-12-13)
- Code: `src/uao/distributed/worker.py` (`uao worker`), node endpoints in
  `server.py`, claim/heartbeat/report/effect ledger in `control.py`.
- Enrollment tokens are single-use and assign pool/site/trust/tenant/labels;
  the node credential is stored 0600 and re-registration with it (e.g. after
  an upgrade) records a `re-registered` event with old/new version.
- Reports carry the lease token; reports for a reclaimed lease are stored with
  outcome `stale` and never applied.
- Effect ledger states: `PENDING → APPLIED | ABSENT | UNKNOWN`. A worker
  crash after `effects-begin` leaves `PENDING`; on lease expiry the coordinator
  dispatches the declared `reconcile_operation` (read-only) or, if none is
  declared, sets the task to `NEEDS_RECONCILIATION` with an approval of kind
  `reconcile` that must be resolved `applied` or `not_applied`.
- Duplicate effects are measured at the receiving system in
  `test_side_effect_not_duplicated_after_worker_crash[crash_after_effect|crash_after_begin]`.
  The external system must honour the `Idempotency-Key` header or provide a
  status query; without either, duplicates cannot be excluded and the human
  reconciliation path is used.
- Safe stop: a `safe_stop` task stops at the next checkpoint when the node has
  not heard from the control plane for `0.6 × lease_ttl`, i.e. before the lease
  can be reclaimed. This relies on bounded clock-rate drift between the node
  (monotonic clock) and the control plane, not on synchronised wall clocks.
- Tested on one host with separate OS processes and a TCP proxy for the
  partition; multi-host/VM deployment and TLS between hosts remain an
  **untested gate**.
