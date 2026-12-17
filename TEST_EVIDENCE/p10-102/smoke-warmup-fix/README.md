# UAO-P10-102: intermittent failure of the performance-benchmark smoke test (defect)

Status: defect fixed in this PR. UAO-P10-102 is not reopened; its benchmark results and their measured values
are unchanged. Default behaviour of `tools/perf_bench.py` is unchanged (`--warmup-min-workflows` defaults to 0).

## Symptom (verified from CI logs)
`tests/distributed/test_perf_bench_smoke.py` failed with `assert m["warmup"]["workflows_discarded"] > 0`
(`assert 0 > 0`) on two different branches, in jobs unrelated to the benchmark:
- `package` job, run 50101105319 (PR #42, sqlite): the PR changes only `tests/test_evaluation_review_fixes.py`.
- `package` job, run 49913518270 (branch p00-002-responsibility-matrix, postgresql).

## Cause
The smoke test uses `--warmup 1`. On a loaded or cold runner the first workflow can take longer than 1 s, so no
workflow completes inside the warm-up and the assertion fails. This is a timing dependency of the test, not a
fault in the measured system.

## Fix
`--warmup-min-workflows N` extends the warm-up until N workflows have completed (bounded by `--wf-timeout`). The
measurement window then starts at the actual end of the warm-up. `warmup.seconds_actual` and
`warmup.min_workflows` are recorded. The smoke test passes `--warmup-min-workflows 1` and asserts
`seconds_actual >= seconds`.

## Reproduction (local, Linux, Python 3.14, sqlite)
Forcing the failure mode with `--warmup 0.01 --levels 1 --duration 2`:
- without the option: `{'min_workflows': 0, 'seconds': 0.01, 'seconds_actual': 0.01, 'workflows_discarded': 0}`
  (the CI failure);
- with `--warmup-min-workflows 1`: `{'min_workflows': 1, 'seconds': 0.01, 'seconds_actual': 0.766,
  'workflows_discarded': 1}`.

`pytest tests/distributed/test_perf_bench_smoke.py`: sqlite passed; postgresql skipped locally (no server). It
runs in the CI job distributed-postgres.

## Limits
This removes the dependency on a fixed 1 s warm-up. It does not make the benchmark's absolute numbers comparable
across hosts (already stated in TEST_EVIDENCE/p10-102/benchmark.md).

## Review round 6 (independent_agent_review APPROVE on c177edf, LOW-1 and LOW-2 fixed)
- LOW-1: when the minimum is not reached by the `--wf-timeout` bound, the run still continues, but it now prints a
  warning to stderr and records `warmup.min_workflows_met: false` and `warmup.completed_at_window_start`. Local
  probe (`--warmup-min-workflows 100000 --wf-timeout 3`, sqlite): warning printed,
  `{'completed_at_window_start': 3, 'min_workflows': 100000, 'min_workflows_met': False, ...}`. The smoke test
  asserts `min_workflows_met is True`.
- LOW-2: `--warmup-min-workflows` rejects negative values (argparse type). `tests/test_perf_bench.py` checks that -1
  exits and 0 is accepted.
- Local runs after the change (Python 3.14.8, sandbox): `tests/test_perf_bench.py` plus the sqlite smoke test gave
  12 passed; the sqlite smoke test alone passed 3 times in a row, and 6 more times in a separate worktree (some
  of them while CPU-heavy mutation runs were going in parallel).
- Open: the first local run after the change failed once in the sqlite smoke test. Its output was not saved, so
  the cause is not known and is not claimed to be this flake or a different one. The failure did not happen in
  the 11 runs after it. If CI shows it again, the assertion text will be recorded here.

## CI failure on f1a091b (introduced by this change, fixed)
CI run 50110733180, `tests (py3.14)`, failed on `assert ... m["tasks_per_s"] == m["workflows"]["per_s"] * 3`
with `3.9999999999999623 == 1.3333333333333206 * 3`. Cause: this change moves t0 to a clock reading, so the window
length is no longer a round number, and `n*3/w` and `(n/w)*3` can differ in the last bits. The benchmark's
definitions are unchanged. The smoke test now compares with `pytest.approx(..., rel=1e-12)`. In the earlier
round-6 note, the one local failure whose output was not saved may have had this cause, but that is not
verified.
