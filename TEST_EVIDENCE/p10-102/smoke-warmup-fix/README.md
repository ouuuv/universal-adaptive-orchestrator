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
