# ADR-0031: Admin console on the distributed API

- Status: Accepted (2026-12-16)
- Work IDs: UAO-P09-101 (admin UI), UAO-P07-101 (UI for the enterprise model).
- Extends: ADR-0003 (zero-build frontend), ADR-0007 (control-plane API), ADR-0017 (domain model),
  ADR-0029 (quotas and budgets).

## Context
`/admin` on a control-plane replica served a placeholder. UAO-P09-101 requires an admin UI for the
enterprise, nodes, plans, approvals and costs that works on the real API, with a smoke test. UAO-P07-101
had its API and CLI done; only its UI was missing.

The API had no read route for tenants, and nothing that showed cost use against the quotas from
ADR-0029.

## Decision

### Same-origin static console, no build step
- Three files in `src/uao/web/`: `admin.html`, `admin.js` (ES module) and `admin.css`.
- No third-party code and no build step, as in ADR-0003.
- Served by the replica at `/admin`, `/admin/admin.js` and `/admin/admin.css`.
- The asset route is a fixed allow-list. No file path is ever built from the request.

### The console holds no authority
- The console is a client of `/v1`. Every action is an API call, and the API checks it with the caller's
  roles, tenant, site scope (ADR-0025) and access context (ADR-0028).
- Platform-only controls, such as creating a tenant, are hidden for other principals as a convenience.
  The API still refuses them.

### Token handling
- The user pastes a principal token. It is stored in the tab's `sessionStorage` and sent as `Authorization: Bearer`.
- It is never stored in `localStorage` or a cookie. There is therefore no ambient credential and no CSRF
  surface: requests use `credentials: "omit"`.
- A 401 response signs the user out.
- Sign-out removes the token and clears the view and all messages.

### Rendering and headers
- All API data is rendered as text nodes. The test checks that the code never uses `innerHTML`,
  `insertAdjacentHTML`, `document.write`, `eval` or style attributes.
- Response headers:
  - `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`
  - `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
    `Cache-Control: no-store`, `Cross-Origin-Opener-Policy: same-origin`.

### Views
| View | Routes |
|---|---|
| Overview | `whoami`, `health`, `ready`, `cluster` |
| Tenants & costs | `GET /v1/admin/tenants`, `GET /v1/admin/tenants/{id}/usage`, `PUT .../quotas`, `POST /v1/admin/tenants` |
| Nodes | `GET /v1/nodes`, `.../history`, `drain` / `undrain` / `deregister`, `POST /v1/admin/enrollment-tokens` |
| Plans | list / filter, submit, detail (tasks, budget, usage, events), `pause` / `resume` / `cancel` |
| Approvals | list by status; `decide` with the displayed `scope_hash`, so a changed action cannot be approved |
| Enterprise model | schema, list / filter, entity (relations, children), history, state transition from the schema's state machine (`if_version`), upsert, link |
| Human tasks | mine / all; `accept`, `refuse`, `complete` |
| Audit | chain list, `verify`, dead letters with replay |

The `ROUTES` table in `admin.js` is checked against the app's real routes: every entry must exist with
the same method.

### New read routes
- `GET /v1/admin/tenants`
  - Platform principals see every tenant; others see only their own.
  - Requires a reader role: admin, operator, viewer or auditor.
- `GET /v1/admin/tenants/{id}/usage`
  - Visibility is the same as `list_workflows`; it requires the same reader roles.
  - Returns the quotas, active and per-status workflow counts, and three cost figures:
    - `committed_active`: the sum of `budget.max_cost` over active workflows. This is the rule that
      admission applies to `max_active_cost`.
    - `consumed_active`: the `usage.cost` charged to active workflows.
    - `consumed_total`: the `usage.cost` charged to all workflows.

## Tests
- `tests/distributed/test_admin_console.py` (in-process app, SQLite and PostgreSQL):
  - headers and CSP
  - asset allow-list
  - no inline code or unsafe DOM sinks
  - route contract
  - tenant boundaries of the new routes
  - committed and consumed cost, using the same rule as admission
- `tests/distributed/test_admin_console_browser.py`: headless Chromium (Playwright) against a real
  control-plane process and a real worker process, on SQLite and PostgreSQL. The test:
  - signs in (a bad token is refused);
  - creates a tenant and sets its quotas (invalid quotas are refused and shown);
  - submits a budgeted plan and follows it to SUCCEEDED, with its charged cost;
  - reads the tenant's costs;
  - approves a request raised by another principal;
  - drains and undrains a node;
  - creates an enterprise-model entity whose name is an HTML/JS payload: it must render as text and never
    run;
  - changes the entity's state and reads its history;
  - verifies the audit chain;
  - checks that a tenant viewer sees only its own tenant.

  Every step is checked through the API, and page errors or CSP violations fail the test.
- CI job `admin-ui-smoke` runs the browser test with `UAO_REQUIRE_BROWSER=1`, so it fails instead of
  skipping. It is not one of the required checks in branch protection. Changing those checks needs
  separate approval.

## Consequences and limits
- The console is English-only and has no localisation.
- It has no SSO/OIDC login: the user pastes a token, so the UI is as strong as token handling. Short-lived tokens
  and OIDC remain open under UAO-P08-001.
- `requirements-ui-test.txt` (Playwright) is a test-only dependency. The control plane does not import it.
- The baseline UI items UAO-P09-001..007 (design system, capability and connector editors, and so on)
  remain separate items.
