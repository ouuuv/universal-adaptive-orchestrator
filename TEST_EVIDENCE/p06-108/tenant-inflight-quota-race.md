# UAO-P06-108 — Tenant-wide `max_inflight_tasks` race (PostgreSQL)

Status vocabulary (directive v2.0 §17): **Statically identified → Reproduced → Fixed → Regression-tested (local)**.
CI-passed / Approved / Merged are recorded on PR #21, not here. `UAO-P06-108` stays **IN_PROGRESS**:
this closes one dimension only.

## Finding

`Coordinator._admit` computed tenant remaining capacity as `limit - COUNT(QUEUED|LEASED)` once per
partition transaction and cached it in `inflight_cache`. Coordinators that own different partitions
run concurrent transactions; under PostgreSQL READ COMMITTED both could read the same committed count
and both admit, exceeding `max_inflight_tasks`.

A second defect was found while testing: when a quota is lowered below the current in-flight count,
`limit - inflight` was negative, which is never `== 0`, so admission became **unbounded**.

## Reproduction on unmodified code (base `335575bfb893ac7cf3cb87f6e7523bfc3cf43b5f`)

- `raw-tenant/repro_script.py.txt` (temporary test, not committed as a test): two coordinators on two
  different partitions, `max_inflight_tasks=1`, a `threading.Barrier` in the enqueue seam so both
  have passed the tenant check before either inserts. Result: tenant in-flight = **2** with limit 1.
  Reproduced 3/3 runs (`raw-tenant/repro-unmodified-335575b.log`).
- New regression tests run against the old coordinator:
  - PostgreSQL: 2 failed (`test_tenant_inflight_quota_is_atomic_across_postgres_coordinators` fails with
    `AttributeError` because the `_tenant_remaining` seam does not exist — not a behavioural
    reproduction; the behavioural one is the script above; `test_lowered_tenant_quota_below_inflight_blocks_new_admissions`
    fails behaviourally) — `raw-tenant/old-code-pg.log`.
  - SQLite: lowered-quota test fails behaviourally — `raw-tenant/old-code-sqlite.log`.

## Fix (`src/uao/distributed/coordinator.py`)

New `Coordinator._tenant_remaining(tx, tenant_id, limit)`:

1. On PostgreSQL, `pg_advisory_xact_lock(hashtextextended('uao.tenant_inflight:'||tenant, 0))`.
   Single-bigint key space, distinct from the two-int tenant+capability lock, so they never alias.
2. `COUNT(*)` of QUEUED/LEASED dispatches **after** the lock, so it sees every dispatch committed by
   the previous holder.
3. Returns `max(0, limit - inflight)` (fixes the lowered-quota defect).

Called only when `max_inflight_tasks` is configured; no lock otherwise. `inflight_cache` remains a
per-transaction local decrement only.

Design notes / decisions:

- Lock order: tenant, then tenant+capability. Transactions touching several tenants in different
  orders may deadlock; PostgreSQL detects it and `SqlStore.run_tx` retries `DeadlockDetected` as
  transient (`src/uao/store/sql.py`, `_is_transient`). No dedicated deadlock test yet.
- Quota row is **not** read `FOR SHARE`. A quota update committed concurrently with an admission may
  be applied one tick late. This is accepted as a decision, not tested; no test for concurrent quota
  update + admission exists.
- SQLite serialises writers, so the lock is PostgreSQL-only.

## Regression tests (`tests/distributed/test_core_inproc.py`)

Shared harness `_race_two_coordinators(...)` (two coordinators, different partitions, barrier proving
both reached admission):

| Test | Purpose |
|---|---|
| `test_tenant_inflight_quota_is_atomic_across_postgres_coordinators` | PG16: expected in-flight = 1 |
| `test_tenant_race_harness_detects_unserialised_admission` | control: lock disabled → harness observes 2 |
| `test_no_tenant_lock_is_taken_without_a_tenant_quota` | spy + `pg_locks`: no tenant lock when unset |
| `test_lowered_tenant_quota_below_inflight_blocks_new_admissions` | clamp; release cycle frees capacity |
| `test_tenant_workflow_and_capability_quotas_compose` | the three quota types compose |

Repetition: 20/20 runs of the 4 PG race tests passed (`raw-tenant/race-repeat-20x.log`).

## Local results (not CI)

Source: base `335575b` + this change (uncommitted at run time; committed in the commit that adds this file).
Linux-6.1.155 x86_64, glibc 2.43, `UAO_REQUIRE_SANDBOX=1`.

| Env | Command | Passed | Failed | Skipped |
|---|---|---|---|---|
| Python 3.12.15 (`/opt/uao/v3.12`) | `python -m pytest -q` | 292 | 0 | 99 |
| Python 3.14.8 (`/opt/uao/v3.14`) | `python -m pytest -q` | 292 | 0 | 99 |
| PostgreSQL 16.16 + py3.12 | `UAO_TEST_STORE=postgresql UAO_REQUIRE_PG=1 UAO_TEST_PG_URL=… python -m pytest -q tests/distributed` | 206 | 0 | 95 |

Skips: SQLite runs skip PostgreSQL parametrisations and PG-only race tests; the PG run skips SQLite
parametrisations. Summary tails in `raw-tenant/pytest-*.tail.txt`; SHA-256 of all raw files in
`raw-tenant/SHA256SUMS`. Full-log SHA-256 (kept outside the repo):
py3.12 `07956107…05c79`, py3.14 `c1a49add…a0e27`, pg `f893d762…f9ede`.

## Gaps (open)

- No test for quota update concurrent with admission (FOR SHARE not implemented — see decision).
- No deterministic multi-tenant deadlock/retry test.
- Remaining P06-108 dimensions: node CPU/RAM limits, budgets, task-level limits, quota lowering with
  active dispatches beyond the clamp.
