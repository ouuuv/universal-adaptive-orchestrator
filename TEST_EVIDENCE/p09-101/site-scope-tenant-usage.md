# Site scope for the tenant usage aggregate (UAO-P08-004 slice, UAO-P09-101)

Date: 2026-12-16. Found during the technical audit of PR #27 (`self_review_by_implementing_agent`).

## Defect
`ControlPlane.tenant_usage` counted every workflow of the tenant (`WHERE tenant_id=?`) for any tenant reader.
A principal restricted to site `plant1` could learn the status counts and consumed/committed cost of other sites,
of site-less workflows and of legacy workflows. Listings were already scoped (ADR-0025/0026). The aggregate was not.

## Fix
`tenant_usage` uses the same rule as `list_workflows`: `labels = _site_labels(store, actor)`.
- `None` (unrestricted reader or admin): tenant-wide view, as before.
- Empty set: nothing is aggregated.
- Otherwise `site_scope.workflow_clause(labels, "uao_workflows.workflow_id")` is appended. Site-less and legacy
  workflows (no `uao_workflow_sites` rows) fail closed.

The response gains `scope.site_restricted`. The admin UI shows a note when the numbers are site-restricted.
This is an additive field, with no schema or migration change. To roll back, revert the commit.

## Test
`tests/distributed/test_abac.py::test_tenant_usage_aggregates_are_site_scoped` (the `store_url` fixture covers SQLite and PostgreSQL 16; PG runs in CI `distributed-postgres`).
It checks one workflow each on plant1, plant2 and `*`, plus a legacy row with distinct costs (1/20/300/4000):
- An operator restricted to plant1 sees exactly 1 workflow and cost 1.0.
- An operator with an empty site set sees nothing.
- An unrestricted operator and the admin see 4 workflows and cost 4321.0.

## Raw evidence (`raw/site-scope/`, `SHA256SUMS`)
- `before-fix-sqlite.log`: the test **fails** against the previous `control.py` (`assert 4 == 1`). This shows the test detects the leak, acting as a mutation check.
- `after-fix-sqlite.log`: the test passes. The single skip is the PostgreSQL parameter (no local PG).
- `full-py3.14-local.{log,xml}`: 383 passed, 0 failed, 186 skipped. 177 skips are PG parameters, 7 need PG concurrency semantics, and 2 need Playwright (run in CI `admin-ui-smoke`).

## Open (recorded under CR-0005, not fixed here)
`/v1/metrics` and `/v1/cluster` return installation-wide counts to any tenant reader. They are neither tenant-scoped nor site-scoped. A separate P08-004 batch is needed.
