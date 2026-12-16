# UAO-P06-108: limits, budgets, node resources and loop bounds (local evidence)

- Date: 2026-12-16
- Branch: `feat/p06-108-complete`
  - Base: `main` = `a11eeb1`, plus `76a2faa` (stored-quota fail-closed / pg_locks probe / test DB cleanup)
- Design: `ARCHITECTURE_DECISIONS/0029-limits-quotas-budgets.md`
- Scope: these are **local results**. CI results are reported separately in the pull request.

## Tested tree
- The runs below were taken on the working tree of this commit before committing: `76a2faa` + this change.
- `src/` and `tests/` are byte-identical to the commit that adds this file. That commit only adds docs,
  roadmap and evidence on top.

## Environment
| Item | Version |
|---|---|
| OS | Linux 6.1.155 |
| Python | 3.12.15 and 3.14.8 (venvs `/opt/uao/v3.12`, `/opt/uao/v3.14`) |
| PostgreSQL | 16.16 |
| Sandbox | `UAO_REQUIRE_SANDBOX=1` for the full runs |

## Commands and results
Counts come from the JUnit XML.

| Run | Command | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| Full suite, py3.12 | `UAO_REQUIRE_SANDBOX=1 python -m pytest -p no:cacheprovider -rfE --junitxml=full-py3.12.xml` | 514 | 353 | 0 | 0 | 161 |
| Full suite, py3.14 | same, with `/opt/uao/v3.14` | 514 | 353 | 0 | 0 | 161 |
| Distributed, PG16 | `UAO_TEST_PG_URL=... UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql python -m pytest -p no:cacheprovider -rfE tests/distributed` | 424 | 270 | 0 | 0 | 154 |
| Race and loop tests, PG16, 20 repeats | `pytest tests/distributed/test_limits.py -k "atomic or loop or race or active_cost"` ×20 | 20 × 18 | 20 × 9 | 0 | 0 | 20 × 9 |

Skips:
- In the SQLite runs, the skipped tests are the PostgreSQL-parametrised cases.
- In the PG run, they are the SQLite-only cases.
- None were skipped because a dependency was missing: `UAO_REQUIRE_PG=1` and `UAO_REQUIRE_SANDBOX=1` turn a
  missing dependency into a failure.

After the runs, `pg_database` held 0 leftover `uao_t_%` test databases.

## Reproduced before the fix
| Defect | Evidence | Result |
|---|---|---|
| Concurrent submits on PG exceed `max_active_workflows=1` | `raw-limits/repro-active-workflows-race.log`, `raw-limits/repro-active-workflows-race-5x.log`. The test ran with the tenant submit lock removed. | 5/5 reproduced: `['ok', 'ok']`, so 2 workflows were admitted against a quota of 1 |
| Unbounded lease-loss loop, non-idempotent task with ABSENT effect | `raw-limits/limits-before-loopfix.log` | test failed before the fix |
| Unbounded lease-loss loop, reconcile dispatch | same log | test failed before the fix |

`limits-before-loopfix.log` contains a third failure, `test_node_cpu_reservation_limits_concurrent_claims`.
That one was a defect in the test, which was missing a coordinator tick after a report. It was not a product
defect.

`test_max_active_workflows_race_harness_detects_unserialised_submits` is kept in the suite as a permanent
control. It asserts that the race still appears with the lock disabled, which shows that the harness
actually creates the concurrency.

## Coverage by acceptance item
Acceptance criterion: "work above a limit is rejected, and a test proves unbounded loops are prevented".

| Level | Tests (`tests/distributed/test_limits.py` unless noted) |
|---|---|
| Task | `max_attempts`, `timeout_seconds`, deadline, `cost`/`cpu`/`memory_mb` bounds; booleans and strings rejected; 501 steps rejected |
| Workflow | budget and deadline bounds; runtime budget with a malformed or negative stored cost fails closed |
| Tenant | `max_steps_per_workflow`; `max_cost_per_workflow` (inherit, reject); `max_active_cost`; concurrent-submit atomicity for `max_active_workflows` and `max_active_cost`; no lock taken without a quota |
| Tenant (`test_core_inproc.py`) | `max_inflight_tasks` |
| Capability (`test_core_inproc.py`) | in-flight quota atomic across PG coordinators |
| Node | CPU reservation limits concurrent claims; RAM; an undeclared dimension does not fit |
| Loops | retry bounded by `max_attempts`; lease loss bounded (idempotent and non-idempotent); a lost reconcile dispatch escalates to a human; cyclic DAG rejected |

## Known gaps
These are also listed in ADR-0029:
- No time-windowed spend budgets.
- No per-pool queue depth limits.
- CPU/RAM is reserved at scheduling only; there is no OS-level enforcement (UAO-P08-005).
- Quotas are read before the lock, so a concurrent quota change may apply one request or tick late. This
  is not tested.

## Raw files
- Location: `raw-limits/`. Hashes are in `raw-limits/SHA256SUMS`.
- Local paths in the logs and JUnit files are replaced with `{work}`.
