# ABAC site scope for workflows, tasks, approvals and audit (ADR-0025) — test evidence

## Environment
Linux 6.1, 2 vCPU, ~7 GB RAM, **one host**; Python 3.14 and 3.12, SQLite 3.53.1. No local
PostgreSQL: the `[postgresql]` variants run in the CI job `distributed-postgres` of the PR.

## Tests
| Test | Checks |
|---|---|
| `test_abac.py::test_workflow_reads_and_listings_are_site_scoped` | list/get (tasks)/events/trace/command: own site visible; other site and site-less → 404; Site entity id and routing label both accepted; unrestricted and admin see all |
| `test_abac.py::test_site_restricted_principals_submit_only_to_their_sites` | 403 with `detail.sites` for `plant2` and `*`; nothing written |
| `test_abac.py::test_workflow_site_scope_is_recorded_from_resolved_routing` | OT step recorded at the gateway's site, human step at the assignee's site |
| `test_abac.py::test_legacy_workflows_without_site_scope_fail_closed` | workflow without site rows hidden from restricted, visible to unrestricted |
| `test_abac.py::test_approval_listing_is_site_scoped` | plant1 owner sees the OT approval, plant2 owner does not |
| `test_abac.py::test_audit_listing_is_site_scoped_for_restricted_auditors` | restricted auditor sees only its workflow's rows |
| `test_http_site_scope.py::test_site_scope_on_workflow_and_audit_routes` | the same over the real FastAPI routes (`/v1/workflows*`, `/trace/otlp`, `/commands`, `/v1/audit`, submit 403) |
| `test_core_inproc.py::test_migrations_are_versioned_reversible_and_non_destructive` | extended for migration 3: rollback order, table renamed aside, re-apply |

## Results (local)
- Before the change (control-plane code from `main`, new tests): the 5 new `test_abac.py` tests fail.
- After: `test_abac.py`, `test_http_site_scope.py` and `test_core_inproc.py` pass on SQLite with py3.14 and py3.12.
- Full suites on both Pythons: see the PR description. The only local failures are the 6 bubblewrap tests,
  which fail the same way on `main` in this sandbox (venv not visible inside bwrap); CI runs them.

## Commands
```
PYTHONPATH=src python -m pytest -p no:cacheprovider tests/distributed/test_abac.py tests/distributed/test_http_site_scope.py tests/distributed/test_core_inproc.py
PYTHONPATH=src python -m pytest -p no:cacheprovider -rf tests
```

## Limits
Single host; access control is tested at control-plane level, not against an external IdP. A mixed
(site-less + site) workflow is hidden from site-restricted principals; entity audit rows are hidden
from restricted auditors rather than filtered individually; no time/context rules.
