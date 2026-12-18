# UAO-P11-009, review findings F13, F14 and F15 (verdict and metric semantics)

Source: evaluation/reviews/2026-12-17_evaluation_reviewer.md, F13-F15 (all low).

## F13: weights did not affect the verdict
- Fix: optional `acceptance.min_weighted_score` (schema: number, `exclusiveMinimum: 0`, `maximum: 1`, both copies
  identical). `_verdict` fails with `weighted_score X < Y` when it is set and missed (inclusive boundary). Without it the
  weights are reported only; `evaluation/README.md` says so. No shipped suite sets it, so no digest changes.
- Tests: `test_f13_*` (verdict with and without the threshold, boundary, the accept-everything validator passing
  `min_pass_rate 0.25` but failing `min_weighted_score 0.25` because its false accepts weigh 2, schema bounds).

## F14: an approval request was counted as error category UNKNOWN
- Fix: an attempt with status `needs_approval` is counted as `NEEDS_APPROVAL`. The authorization suite now reports
  `{"AUTHORIZATION": 10, "NEEDS_APPROVAL": 6}`. `non_success_rate` is unchanged in value (an approval request is still
  not a success); only the category name changes.
- Test: `test_f14_*`.

## F15: misleading names
- Fix: the sampling fields `pass_at_k` and `majority` are renamed `any_pass` (at least one of n passed; not the unbiased
  pass@k estimator) and `majority_pass` (more than half passed; a tie is not a majority, `majority_pass()`).
  Report fields only; they are not part of the result digest.
- Tests: `test_f15_*`; `tests/test_evaluation_scope.py` updated to the new names.

## Results
- `eval-summary.txt`: `tools/eval_suite.py --baseline` exit 0, 12/12 digests match (none changed; case count 65).
- `pytest-evaluation-py3.14.log`: the three evaluation test files, 174 passed. Full local suite (py3.14, SQLite): exit 0.
- `mutation_checks.py`: 6 mutants (threshold ignored, exclusive boundary, threshold always applied, UNKNOWN again, old
  names, tie counted as majority): 6/6 killed (`mutation_checks.log`).

## Not verified here
CI on Python 3.11-3.13. Independent review pending. F16-F18 and F9 remain open; UAO-P11-009 stays IN_PROGRESS.
