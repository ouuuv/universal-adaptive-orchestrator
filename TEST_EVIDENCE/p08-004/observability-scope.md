# P08-004: aggregate leak through `/v1/metrics` and `/v1/cluster` (CR-0005, ADR-0032)

- Base: `main` at `807dd05`. Branch: `fix/p08-004-metrics-cluster-scope`.
- Local run: Linux, Python 3.14.8, SQLite only (no local PostgreSQL). PostgreSQL 16 cases of the same
  tests run in CI job `distributed-postgres`; the browser check runs in CI job `admin-ui-smoke`.
  CI run links are recorded in the PR.
- This is a self-review by the implementing agent, not an independent human review.

## Reproduced defect
On `807dd05`, any authenticated principal could call `/v1/metrics` and `/v1/cluster` and get counts and
infrastructure state for the whole installation. With the new tests and the **old** server/metrics code
(`raw/observability-scope/m0-before-fix-main-code.log`): 4 failed, 1 passed. For example, a `viewer` of
tenant `beta` read `uao_workflows` including the 3 workflows of `acme`, and `/v1/cluster` returned 200.

## Fix (summary; details in ADR-0032)
- Tenant principals (including a tenant `admin`) get `uao_metrics_scope{scope="tenant"}` and only
  workflow/task/dispatch counts of their tenant, filtered by their site scope (fail-closed).
- Installation-wide metrics and `/v1/cluster`: only a tenant-`*` principal without site restriction.
- New `monitor` role. A credential with only `monitor` reaches `/v1/metrics`, `/v1/cluster`,
  `/v1/whoami`; all other routes 403 (checked on the matched route template, closed by default).
- `submitter`, `approver`, `steward` (and roles without observability) get 403; anonymous 401.

## Tests (`tests/distributed/test_observability_scope.py`, each on SQLite and PostgreSQL)
| Test | Negative / positive |
|---|---|
| `test_tenant_readers_get_only_their_tenant_and_no_infrastructure` | acme readers see 3, beta readers 5; no replica/partition/outbox series; cluster 403 (also for a tenant admin) |
| `test_site_restricted_readers_count_only_readable_workflows` | plant1 reader counts 1; empty site set 0; beta reader restricted to plant1 counts 0 (site-less workflows fail closed) |
| `test_installation_wide_view_needs_an_unrestricted_platform_principal` | positive: bootstrap admin, `*` monitor, `*` viewer see 8 and cluster 200; negative: `*` monitor with site restriction gets cluster 403 and 0 |
| `test_monitor_role_grants_observability_only` | monitor (`*` and tenant) refused on workflows, audit, submit, admin tenants, nodes, approvals, capabilities; whoami 200; monitor+viewer keeps viewer reads |
| `test_other_roles_and_anonymous_callers_are_refused` | anonymous 401; submitter/approver/steward 403 |

Browser (`test_admin_console_browser.py`): a `beta` viewer opening the overview sees the Cluster card
refused with 403 and no replicas table.

## Mutation checks (`raw/observability-scope/`)
| Run | Change | Result |
|---|---|---|
| `m0-before-fix-main-code` | server/control/metrics/common from `807dd05` | 4 failed, 1 passed |
| `m1-cluster-guard-removed` | `/v1/cluster` without `require_platform_observer` | 3 failed, 2 passed |
| `m2-metrics-unscoped` | `render_metrics(replica, None)` for everyone | 3 failed, 2 passed |
| `m3-monitor-guard-removed` | no monitor route allow-list | 1 failed, 4 passed |
| `m4-platform-ignores-sites` | `*` principal is platform even with site restriction | 1 failed, 4 passed |
| `m5-tenant-metrics-ignore-sites` | tenant metrics without site filter | 1 failed, 4 passed |
| `after-fix` | branch code | 5 passed (PG variants skipped locally) |

Full local suite on the branch: 581 tests, 0 failures, 0 errors, 192 skipped (PostgreSQL and browser
tests; they run in CI) — `raw/full-suite-sqlite-py3.14.junit.xml`.

## Legacy `/metrics` (`src/uao/api.py`, `uao serve`)
Inspected, not changed. The legacy single-process server has no tenant model, binds to `127.0.0.1` by
default and has no authentication on any route. That is the open P08-001 gap (`UAO_AUTH_REQUIRED`,
ADR-0010), not a cross-tenant leak. It stays recorded under P08-001.

## Still open (not hidden)
- `UAO-P08-004` stays `NOT_STARTED`: its baseline hard dependency `UAO-P08-001` has not started.
- `UAO-P08-101` stays `IN_PROGRESS` 90% (P08-001 and P08-004 open).
- `*` principals with non-admin roles list every tenant in list endpoints, while `get_workflow` for
  another tenant returns 404 to them. Inconsistent but not a tenant-principal leak; follow-up under P08-004.
- Behaviour change: scrapers using a tenant token now see their tenant only; use a `*` monitor principal.

## CI flake on the first head (`522ed80`), recorded, not hidden
- Run 49800413563, job `tests (py3.14)`: `tests/distributed/test_sqlite_fence.py::test_heartbeating_holder_is_busy_not_frozen`
  failed (`raw/ci/run-49800413563-tests-py3.14-failed.log`). The other 7 required checks passed on the same head,
  including `tests (py3.12)` running the same test.
- The fence log says `held the write lock for 5.1s without a heartbeat for 4.4s (stall=1.0s)` inside a loop
  bounded at 2.0s: the test process itself was not scheduled for about 4.4s on the runner. In this test
  the observer and the "heartbeater" are the same thread, so a pause of the test process looks like a
  silent holder. In production the holder heartbeats from its own thread every `stall/4`.
- Not related to this change: `src/uao/store/sqlite_fence.py` and the test are unchanged since `a8558ae`.
- Residual risk kept open: a pause of the whole host longer than the stall can make the fence kill a
  live SQLite writer (availability cost; fencing tokens keep correctness, ADR-0024). Tracked in
  `EXECUTION_STATUS.md` open risks. The failed job was re-run once (attempt 2 of run 49800413563): all jobs passed. The final head gets a fresh full CI run.
