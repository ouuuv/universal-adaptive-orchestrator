# ADR-0020: REST routes in the HTTP connector and the ERP simulator

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P04-103, UAO-P11-103.

## Decision
- `protocol: http` manifests may declare `entrypoint.routes = {operation: {method, path, not_found?}}`. Paths take
  `{placeholders}` from the input (URL-encoded) and `{idempotency_key}`; POST/PUT/PATCH send the raw input as JSON;
  every routed call sends `Idempotency-Key` and `traceparent`. `not_found: absent` maps a 404 to
  `{"applied": false}` for reconcile lookups. Manifests without `routes` keep the legacy envelope.
- Redirects are never followed (SSRF via redirect). Distributed workers set `UAO_EGRESS_ENFORCE=1`, so every HTTP
  connector call passes the egress guard (`UAO_EGRESS_ALLOWLIST`, private ranges blocked).
- `uao.sim.erp` (`uao erp-sim`) is a deterministic ERP stand-in for tests and demos: purchase orders, goods
  receipts, three-way-matched invoices, payments, employees, suppliers, stock; bearer auth; `Idempotency-Key`
  replay and reuse detection; lookup by key; admin-token fault injection (`fail_next`, `drop_after_commit`).

## Consequences
- Real ERP products (SAP, Oracle, Odoo …) were **not** contacted; their APIs differ and need their own manifests
  and contract tests.
