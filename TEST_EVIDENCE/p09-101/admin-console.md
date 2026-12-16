# UAO-P09-101 (+ UAO-P07-101 UI): admin console on the real API — evidence

ADR: `ARCHITECTURE_DECISIONS/0031-admin-console.md`.

## Acceptance criteria and where they are tested
| Criterion | Test |
|---|---|
| Admin UI for enterprise (tenants, enterprise model), nodes, plans, approvals, costs | `tests/distributed/test_admin_console_browser.py::test_admin_console_smoke_on_the_real_api` |
| Works on the real API | Same test. A real `uao server` process and a real `uao worker` process; every UI action is checked through the API |
| Smoke test | Same test: headless Chromium (Playwright 1.66.0), on SQLite and PostgreSQL 16 |
| P07-101 "API and UI" | Enterprise model view: create an entity, change its state through the schema state machine, read its history |
| UI does not weaken security | `test_admin_console.py`: CSP and headers, asset allow-list, no inline code, no `innerHTML`-style sinks. The browser test renders an HTML/JS payload in an entity name: it is shown as text, nothing runs, and no `<img>` is created. Tenant viewers see only their own tenant |
| New read routes respect tenant boundaries | `test_admin_console.py::test_tenant_list_and_usage_respect_tenant_boundaries` |
| Cost view matches admission | `test_admin_console.py::test_tenant_usage_reports_committed_and_consumed_cost_against_quotas`: committed cost uses the same rule as `max_active_cost` admission, and the 429 that admission returns shows the same `committed` value |

## Mutation checks (local)
Each regression was introduced on purpose, then reverted.

| Mutation | Result |
|---|---|
| Render text values with `insertAdjacentHTML` instead of text nodes | Browser smoke test fails, and the sink check in `test_console_is_served_with_strict_headers_and_no_inline_code` fails |
| `list_tenants` returns all tenants, and `tenant_usage` drops its tenant check | `test_tenant_list_and_usage_respect_tenant_boundaries` fails |

## Local runs
- Base commit: `f42f941` plus the CodeQL fixes below; `src/` and `tests/` are identical to the commit that adds this file. (The first run at base `8ae4066` gave the same counts.)
- Environment: Linux 6.1.155, Python 3.12.15 / 3.14.8, PostgreSQL 16.16, Chromium headless shell (Playwright 1.66.0 build 1259).
- Script: `raw/run.sh`.

| Run | Command | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| full py3.12 | `UAO_REQUIRE_SANDBOX=1 /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE` | 566 | 381 | 0 | 0 | 185 |
| full py3.14 | same with `/opt/uao/v3.14` | 566 | 381 | 0 | 0 | 185 |
| PG16 `tests/distributed` | `UAO_TEST_PG_URL=... UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql ... tests/distributed` | 475 | 297 | 0 | 0 | 178 |
| admin UI (browser) | `UAO_REQUIRE_PG=1 UAO_REQUIRE_BROWSER=1 python -m pytest tests/distributed/test_admin_console_browser.py tests/distributed/test_admin_console.py` (venv with `requirements-ui-test.txt`) | 10 | 10 | 0 | 0 | 0 |

About the skips:
- In the full runs, the browser test skips because those venvs have no Playwright. It runs in the "admin UI" row above, and in the CI job `admin-ui-smoke` with `UAO_REQUIRE_BROWSER=1`, where a missing browser fails the job.
- The other skips are the other store's parameterised cases.

Raw JUnit and logs are in `raw/`, with screenshots from the browser run in `raw/screenshots/`. Local paths are replaced with `{work}`, and hashes are in `raw/SHA256SUMS`.

## Not covered
- Login is by pasting a token; there is no OIDC/SSO (UAO-P08-001).
- The console is English-only.
- Baseline UI rows UAO-P09-001..007 are still NOT_STARTED. This includes UAO-P09-005, which is a listed dependency of UAO-P09-101.
- `admin-ui-smoke` is not in branch protection's required checks. Adding it needs separate approval.

## CodeQL fixes (after the first push)
CodeQL flagged two alerts on PR #27; both are fixed in the commit that refreshes this file:
- `py/path-injection` (`server.py`, `/admin/{asset}`): the route no longer builds a path from the request. A fixed map `name -> (path, media type)` is looked up, and unknown names return 404.
- `py/bad-tag-filter` (`test_admin_console.py`): the regex check for inline handlers and scripts is replaced by a stdlib `html.parser` scan. A mutation check (adding `onload=` to `admin.html`) makes the test fail.
