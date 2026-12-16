# CR-0006: local evidence (owner decisions D-1 to D-8)

- **Date:** 2026-12-16
- **Base:** `main` = `eb5c3a0ab6d818298f43d139faee505c8bc4fca4`. The runs used the final working tree of this change; only this README and the documentation files were edited afterwards.
- **Classification:** `self_review_by_implementing_agent`. Not an independent review.
- **Scope:** CR-0006 decisions D-2 to D-8, the seven status updates and the new direct tests. D-1 (the evidence review of the governance items P00–P02 and P03-006) is a separate work item and is not closed here.

## Environment

| Item | Value |
|---|---|
| OS | Linux 6.1.155 (sandbox VM) |
| Python | 3.11.17, 3.12.15, 3.13.16, 3.14.8 (one virtualenv per version; requirements.txt plus `psycopg[binary]`) |
| PostgreSQL | 18.7 local, `UAO_TEST_PG_URL=postgresql://uao@127.0.0.1:55432/postgres` (no password; local test cluster only) |
| Sandbox | bubblewrap 0.11.1, `UAO_REQUIRE_SANDBOX=1`, so a missing sandbox fails instead of skipping |
| Benchmarks | `UAO_BENCH_PG_PIDFILE=/tmp/pgdata/postmaster.pid` |

## Commands

```sh
python -m compileall -q src tests tools                      # exit 0
# one run per interpreter, sequential (no CPU contention between runs)
python -m pytest -rA -p no:cacheprovider --junitxml=pytest-py<V>.xml

# package (D-8): build, install into a clean venv, test the installed wheel
python -m build --outdir dist .
uv venv pkgvenv && uv pip install dist/uao-0.1.0-py3-none-any.whl "pytest>=9.2.0" "httpx>=0.29.0" "psycopg[binary]>=3.2"
cd /tmp && pkgvenv/bin/uao --help && pkgvenv/bin/python -c "<site-packages + packaged schema assertions>"
tar --exclude=./src --exclude=./dist -cf - . | tar -xf - -C repo-copy   # repository copy without src/
cd repo-copy && test ! -e src
UAO_REQUIRE_PG=1 pkgvenv/bin/python -m pytest -rA -p no:cacheprovider --junitxml=pytest-package.xml \
  --deselect tests/test_baseline_integrity.py::test_traceability_matrix_current_and_paths_exist
```

The CI `package` job (`.github/workflows/ci.yml`) runs the same steps on Python 3.11 with a PostgreSQL 16 service.

## Results

| Run | Passed | Failed | Skipped | Deselected | Duration | JUnit |
|---|---|---|---|---|---|---|
| Python 3.11.17 | 599 | 0 | 9 | 0 | 526 s | `pytest-py3.11.xml` |
| Python 3.12.15 | 599 | 0 | 9 | 0 | 539 s | `pytest-py3.12.xml` |
| Python 3.13.16 | 599 | 0 | 9 | 0 | 549 s | `pytest-py3.13.xml` |
| Python 3.14.8 | 599 | 0 | 9 | 0 | 537 s | `pytest-py3.14.xml` |
| Installed wheel (3.11) | 598 | 0 | 9 | 1 | 527 s | `pytest-package.xml` |

Skips, identical in every run:
- 2 × `test_admin_console_browser.py`: Playwright is not installed locally. These tests run in the required CI job `admin-ui-smoke`.
- 4 × `test_core_inproc.py` (multi-coordinator quota race): the SQLite variant is skipped because the race needs PostgreSQL row locking. The PostgreSQL variants ran and passed.
- 3 × `test_limits.py` (concurrent submit race): the SQLite variant is skipped because the race needs PostgreSQL READ COMMITTED semantics. The PostgreSQL variants ran and passed.

The deselected test in the package run is `test_traceability_matrix_current_and_paths_exist`. It checks that the traceability matrix cites existing `src/` paths, which is a property of the source tree, and it runs in every other run. The installed-package check comes from the smoke step and from every other test importing `uao` from `site-packages`.

Artifacts: `dist.sha256` holds the hashes of the wheel and the sdist from the local build. `SHA256SUMS` holds the hashes of every file in this folder except this README.

## Failures seen during the work (not hidden)

1. **Package test with an incorrectly prepared copy.** In a first package run, the copy excluded `.git` and the traceability test was not deselected. That run had 2 failures: `test_perf_bench_smoke[sqlite]` (empty `git_sha` because `.git` was missing) and `test_traceability_matrix_current_and_paths_exist` (no `src/` in the copy). It also skipped 146 PostgreSQL tests because no URL was set. All three are artefacts of how the copy was prepared, not product defects. The job was corrected (keep `.git`, deselect the source-tree test with its reason, add PostgreSQL), and the rerun above passed.
2. **Sandbox and an interpreter under `/home`** (see F8; also reproduced in CI). A preliminary 3.11 run used a uv-managed interpreter under `/home/user/.local/share/uv/python`. Two tests failed: `test_host_files_secrets_and_env_are_invisible` and `test_process_connector_runs_inside_sandbox_when_required`. The cause is that `security/sandbox.py` binds the interpreter prefix read-only, so `/home` becomes visible as `dir:user`, containing only the interpreter path. The run passes with the same version installed under `/tmp`, and CI installs Python under `/opt/hostedtoolcache`. **Limit (documented, not fixed):** the sandbox's "`/home` is invisible" property depends on the interpreter not being installed under `/home`. The exposure is read-only and limited to the interpreter tree, but it is real for such installs.

## Findings and fixes

| # | Finding | Status |
|---|---|---|
| F1 | **Fail-open schema validation (D-8).** An installed wheel used outside the repository resolved `schema_dir=./schemas` against the working directory. `registry.py` then skipped manifest JSON-Schema validation silently. | Fixed: schemas are shipped in `uao/schemas/` (byte-identical to `schemas/`, enforced by `tests/test_packaged_schemas.py`), are the default `schema_dir`, and a missing configured schema now raises `ValidationError` (fail-closed). |
| F2 | The legacy memory store (`uao serve`, `memory.py`) has no `source_version` field. The other five provenance fields are present (`tests/test_memory_provenance.py`). | Open, recorded under A-6d = PARTIAL. D-7 keeps `uao serve` in scope. |
| F3 | `roadmap_path` defaults to `./roadmap/ROADMAP.csv`, which is relative to the working directory, as F1 was. | Open; the roadmap is not a security control, so there is no fail-open. |
| F4 | The sandbox has no seccomp filter and no `RLIMIT_NPROC` (from the CR-0006 review). | Open (P04-003). |
| F5 | `HttpConnector.cancel` and `get_status` are no-ops. | Open; the D-3 gate is in `blocked_by` of P04-101. |
| F6 | Explicit owner approval of ADR-0006 is not recorded. | Open; the D-2 condition (`CR-0006-E2`) stays open, and ADR-0006 now states this. |
| F8 | **Sandbox exposure when the interpreter is under `/home`.** `security/sandbox.py` binds the interpreter prefix read-only, so with an interpreter or venv under `/home` the sandbox can see `/home/<user>/…`, but only the interpreter tree, read-only. Found locally (uv interpreter in `/home/user/.local`) and in CI: run [49871840995](https://github.com/ouuuv/universal-adaptive-orchestrator/actions/runs/49871840995), job `package`, on head `4e62ba8`, venv in `$RUNNER_TEMP=/home/runner/work/_temp`. Two tests failed: `test_host_files_secrets_and_env_are_invisible` (`/home` = `dir:runner`) and `test_process_connector_runs_inside_sandbox_when_required`. | **Open, not fixed.** The tests were not weakened. The `package` job now builds its venv under `/tmp`, matching the location used by the other jobs. Deployments that run `uao` from a venv under `/home` get this partial exposure until P04-003 adds a neutral mount for the interpreter. |
| F7 | The audit chain has no version field. The v1 format is pinned by golden hashes (`tests/distributed/test_audit_format.py`), but there is no versioned format and no cross-version compatibility test yet. | Open; the D-4 condition (`CR-0006-E11`). |

## New direct tests

- `tests/distributed/test_http_timeout.py`: covers the HTTP connector timeout at connector level, and on a cluster with step `timeout_seconds=1` and `max_attempts=2` on SQLite and PostgreSQL. A mutation check, hardcoding the worker timeout to 30 s, made it fail; the code was restored.
- `tests/distributed/test_domain_inproc.py::test_six_provenance_fields_on_entities_relations_facts_and_export`
- `tests/test_memory_provenance.py`: the legacy store; it documents the F2 gap.
- `tests/distributed/test_audit_format.py`: v1 golden hashes plus an independent recomputation.
- `tests/test_cascade_exceptions.py`: the builder fails on a missing, stale, inexact or duplicated cascade exception.
- `tests/test_packaged_schemas.py`: F1.

## Limits

- Single host and a single run per version; flakiness is not measured here. The known intermittent tests (ADR-0024 fence and the PostgreSQL store-and-forward test) passed in all five runs.
- Python 3.12 and 3.14 are the only CI-required test versions until branch protection is updated. 3.11, 3.13 and `package` are added to CI by this change.
- The local PostgreSQL is 18.7; CI uses 16.
- No real PLC/OT, no production deployment, and nothing published to a package index.
