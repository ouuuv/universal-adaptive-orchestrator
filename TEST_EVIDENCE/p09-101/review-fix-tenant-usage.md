# UAO-P09-101 review follow-up: `tenant_usage` and malformed stored costs

## Finding
The `xuuux-voox` review of PR #27 (on head `befd90f`) found that `GET /v1/admin/tenants/{id}/usage` returned a 500 when a workflow's stored `usage_json.cost` was malformed. The code was `float(loads(...).get("cost", 0) or 0)`, which raises on values such as `"abc"`, and on usage that is not an object.

Status:
- Statically identified (review).
- Reproduced: with the old line restored, the new test fails with `ValueError: could not convert string to float: 'abc'`. The log is `raw/review-fix/mutation-tenant-usage.log`.
- Fixed and regression-tested.

## Fix
- **`_charged_cost()`** in `control.py`:
  - Missing usage or cost counts as 0.
  - Any of the following is **malformed**: a value that is not a finite, non-negative number (strings, booleans, negative, `1e999` = inf), usage that is not a JSON object, or corrupt JSON.
- **Malformed rows** are excluded from the sums and counted in a new field, `cost.malformed_usage_records`. They are never a 500, and never summed as a number.
- **Admission is unaffected.** Admission uses `budget.max_cost` and already fails closed (P06-108). This is only the read view.
- **UI:** the tenant view shows "malformed usage records (excluded)" (`data-testid="cost-malformed"`). See `raw/review-fix/screenshots/admin-tenant-costs.png`.
- **API change (additive):** the `cost` object of the usage response has one more key.

## Tests
`test_tenant_usage_reports_committed_and_consumed_cost_against_quotas` (SQLite and PostgreSQL) now also stores six malformed forms in turn and checks each:
- `{"cost": "abc"}`
- `{"cost": true}`
- `{"cost": -1}`
- `{"cost": 1e999}`
- `[1, 2]`
- `{not json`

Each one must give a 200, the malformed row must be excluded from the sums, and `malformed_usage_records` must be 1.

## Local runs
- **Base:** `e081cf5`, which is `befd90f` merged with `feat/p06-103-complete` at `5bcea2e` (main with #25, plus the #26 review fix), plus this change.
- **Environment:** Linux 6.1.155, Python 3.12.15 / 3.14.8, PostgreSQL 16.16, Chromium headless shell (Playwright 1.66.0).
- **Script:** `raw/review-fix/run.sh`.

| Run | Tests | Passed | Failed | Skipped |
|---|---|---|---|---|
| full py3.12 | 567 | 382 | 0 | 185 |
| full py3.14 | 567 | 382 | 0 | 185 |
| PG16 `tests/distributed` | 476 | 298 | 0 | 178 |
| admin UI (browser + HTTP, both stores) | 10 | 10 | 0 | 0 |

Raw JUnit and logs are in `raw/review-fix/`. Local paths are replaced with `{work}`, and hashes are in `raw/review-fix/SHA256SUMS`.
