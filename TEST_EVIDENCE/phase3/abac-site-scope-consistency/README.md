# Site-scope consistency (ADR-0026) — test evidence

## Environment
Linux, 2 vCPU, ~7 GB RAM, **one host**; Python 3.14 and 3.12, SQLite. No local PostgreSQL: the
`[postgresql]` variants run in the CI job `distributed-postgres` of the PR (see the PR description for the run).
Evidence level: code + tests + local run; CI on the PR head SHA. Not staging, not multi-host.

## Tests (`tests/distributed/test_site_scope_consistency.py`, sqlite + postgresql)
| Test | Checks | Red on code before ADR-0026 |
|---|---|---|
| `test_mixed_tagged_and_untagged_workflows` | plant1+`*` hidden from plant1 and plant1+plant2 principals; plant1+plant2 visible only to a principal with both sites | no (characterises ADR-0025) |
| `test_approval_without_context_site_is_scoped_by_its_workflow` | `requires_approval` step in a plant2 workflow: plant1 approver → 404 (same as a missing id), plant2 approver decides | **yes** (plant1 approver could decide) |
| `test_human_tasks_are_scoped_by_their_workflow` | list/get/accept for other-site, site-less, legacy and missing tasks → empty/404; admin and unrestricted see all | **yes** |
| `test_dead_letters_are_scoped_by_their_workflow` | restricted operator sees only its workflows' dead letters | **yes** |
| `test_nodes_are_scoped_by_their_site` | node list/history/drain of plant2, `*` and missing nodes → hidden/404 | **yes** |
| `test_site_scope_survives_migration_rollback_and_roll_forward` | migration 3 rolled back: restricted reads raise (fail closed), admin reads work; re-applied: identical scope | no (characterises rollback) |
| `test_http_routes_apply_the_same_scope` | the same over real FastAPI routes: `/v1/nodes*`, `/v1/dlq`, `/v1/human-tasks*` | — |

Changed expectation: `test_abac.py::test_ot_steps_are_routed_to_the_gateway_site_and_approvals_are_site_scoped`
now expects `NotFound` instead of `Forbidden` for the foreign-site approver (still a denial; no existence oracle).

## Results (local)
- Before (stashed `src/` changes, new tests): 4 tests fail as marked above.
- After: 7/7 pass on SQLite, repeated 5 times with no failures; `test_abac.py`, `test_http_site_scope.py`,
  `test_domain_inproc.py` and `test_core_inproc.py` pass.
- Full suites on py3.14/py3.12: see the PR description (the 6 bubblewrap tests fail locally on `main` too, because the venv
  is not visible inside bwrap; CI runs them).

## Commands
```
python -m pytest -p no:cacheprovider -rA tests/distributed/test_site_scope_consistency.py
python -m pytest -p no:cacheprovider -rf tests
```
