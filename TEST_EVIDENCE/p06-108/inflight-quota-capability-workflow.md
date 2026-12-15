# UAO-P06-108 (partial) — capability and workflow in-flight quotas

Status of the Work Item: **IN_PROGRESS**. This evidence covers only the
`max_inflight_tasks_per_capability` and `max_inflight_tasks_per_workflow`
dimensions plus quota validation. Node CPU/RAM limits, budgets per
tenant/task/capability/node, and the tenant-level PostgreSQL race (see "Known
gaps") are **not** covered.

## Environment (local run, not CI)

| Item | Value |
|---|---|
| Code under test | base `73e7539d65d123905b23ef4f32ddf76f65e2ded1` + the working-tree changes committed together with this file (the commit that adds this file) |
| Host | Ubuntu 26.04.1 LTS, kernel 6.1.155, 2 vCPU, single host |
| Python | 3.12.15 and 3.14.8 (venvs under /opt, so the sandbox does not bind /home) |
| Key deps | fastapi 0.168.1, psycopg 3.3.10 |
| PostgreSQL | 16.16 (pgdg), local, `UAO_TEST_PG_URL=postgresql://postgres:***@localhost:5432/postgres` |
| bubblewrap | system package, `UAO_REQUIRE_SANDBOX=1` |

CI results for the pushed head are recorded on PR #21 (a file cannot reference the CI run of its own commit).

## Commands and results

```
UAO_REQUIRE_SANDBOX=1 python3.12 -m pytest -rA -p no:cacheprovider    -> 289 passed, 92 skipped, 0 failed
UAO_REQUIRE_SANDBOX=1 python3.14 -m pytest -rA -p no:cacheprovider    -> 289 passed, 92 skipped, 0 failed
UAO_TEST_PG_URL=... UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql \
  python3.12 -m pytest tests/distributed -rA -p no:cacheprovider      -> 201 passed, 90 skipped, 0 failed
```

Skip accounting (no hidden skips):
- SQLite jobs: 90 skips are PostgreSQL parametrisations ("PostgreSQL not available"), 2 are the
  PostgreSQL-only race tests ("needs PostgreSQL row locking semantics").
- PostgreSQL job: 90 skips are the SQLite parametrisations (`UAO_TEST_STORE=postgresql`).

Repeatability of the race tests on PostgreSQL 16: `-k "atomic_across or race_harness"` run 10 times, 10/10 passed.

Raw log SHA-256 (logs kept by the agent, not committed):

```
4cf97be13e15f079ba38a9ca74e6fe11dac9b614542a35eb1cf4f53fe04a8eb9  pytest-3.12.log
1a4add1be6373054f0b7d5b7c0e9be27bf48018e2b2c876287232f728346f7c4  pytest-3.14.log
c4ecd61276f74f21f580f08faf98b39efffa8869e406da7b7662076697707bc3  pytest-pg.log
49d8035c38e3131e3eb3720ef1fae666a705bb11d713021e8708cd32c5992116  pytest-3.12.xml
d80b73584114a0ae8e013b195ed6f0aaf4e0515b63486a8fe7a55cf0012fd558  pytest-3.14.xml
11f5300d2c18f241975f09c1be91a69b459abe96375e391936f045f94722db26  pytest-pg.xml
```

## What the tests prove

| Test | Assertion |
|---|---|
| `test_capability_inflight_quota_limits_only_that_capability` | limit 1 holds one capability back while another capability dispatches |
| `test_workflow_inflight_quota_limits_parallel_tasks` | one DAG is bounded to its per-workflow limit |
| `test_workflow_quota_does_not_block_other_workflows` | a workflow at its limit does not stall a second workflow of the same tenant |
| `test_zero_workflow_quota_blocks_then_releases` | 0 is a hard stop; removing it releases the work |
| `test_quota_values_reject_negative_or_non_integer_values` | -1, true, "3", 1.5 are rejected |
| `test_capability_inflight_quota_is_atomic_across_postgres_coordinators` | two real coordinators on two partitions both reach admission (barrier placed **before** the advisory lock; a broken barrier fails the test), exactly one is admitted, in-flight = 1 |
| `test_capability_race_harness_detects_unserialised_admission` | control: the same harness without the advisory lock admits both (in-flight = 2), so the race test is not vacuous |
| `test_capability_quota_releases_after_cancel` | cancel frees the slot for the waiting workflow |
| `test_capability_quota_releases_after_terminal_failure` | terminal failure frees the slot |
| `test_capability_quota_releases_after_lease_expiry_and_reclaim` | lost lease -> EXPIRED, in-flight never exceeds 1 across reclaim/retry ticks, capacity is reused (not leaked), both workflows finish on another node |
| `test_capability_quota_holds_across_retries` | retries re-enter admission; peak in-flight = 1 across 4 attempts (kept below the 5-failure circuit-breaker threshold) |

## Design note: advisory-lock cost

`pg_advisory_xact_lock(hashtext(tenant), hashtext(capability))` is transaction-scoped and is
held until the partition tick commits. Admissions for the **same tenant + capability** from other
coordinators wait for that commit; other capabilities and tenants are unaffected. A long tick
therefore adds latency to that key only. No load measurement was done here; it belongs to
UAO-P10-102 (benchmark harness). `hashtext` collisions can only cause extra serialisation, never
a missed limit.

## Known gaps (not closed by this change)

1. Tenant-level `max_inflight_tasks` is also check-then-insert across partitions and has **no**
   cross-coordinator lock on PostgreSQL; the same race likely applies. Not tested here; follow-up
   under UAO-P06-108.
2. Per-workflow quota relies on single-partition ownership of a workflow (fenced transaction); no
   additional lock is taken.
3. Node CPU/RAM enforcement (UAO-P06-103) and budgets per tenant/task/capability/node are out of scope.
4. Results are single-host and local; they are not CI results and not multi-host.
