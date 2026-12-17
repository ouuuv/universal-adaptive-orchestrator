# UAO-P11-009, review findings F10 and F12

Source: evaluation/reviews/2026-12-17_evaluation_reviewer.md, F10 (low) and F12 (low).

## F10: `equals` is type-strict
- Problem: `equals` used Python `==`, so `true == 1 == 1.0` passed, and the reviewer's mutant M1 (counts reported
  as floats) survived.
- Fix: `src/uao/evaluation.py` `strict_equal` is used by both the `equals` check and the rubric `equals`
  criterion. A bool equals only a bool. An int and a float are different unless the check sets
  `numeric: loose`. Lists compare by position, objects by key set. `numeric` is added to the suite schema (both
  copies are identical).
- Tests: `test_f10_strict_equal` (13 cases), loose mode, `equals` check, rubric criterion,
  `test_f10_reviewer_mutant_m1_float_counts_is_caught`, and
  `test_f10_float_counts_fail_on_equals_alone_without_an_output_schema` (isolates F10 from F8).
- Mutation: putting `==` back in the `equals` check makes both M1 tests fail (verified locally).

## F12: json-validator cases and invalid schema
- `empty-schema-accepts` now passes `schema: {}` explicitly; `schema` is required by the operation's input_schema.
- New case `invalid-schema-rejected`: `{type: 5}` gives status failed and error_category INVALID_INPUT. Before,
  it crashed with TypeError inside `iter_errors`. `src/uao/connectors/builtin.py` `_validate_json` now calls
  `check_schema` first and raises `ConnectorError(INVALID_INPUT)`.
- `test_accept_everything_validator_is_caught_and_weighted` was updated for 6 cases: there are 4 false accepts at
  weight 2, so pass_rate is 2/6 and weighted_score is 2/10.
- Not done (platform defect, outside P11-009): the reviewer's "missing required input" case is not added.
  `ValidationEngine.validate_input` exists but no execution path calls it. `operation.input_schema` is declared in
  every manifest and never enforced, by either the single-node delegation or the distributed path (checked with
  `rg "validate_input\(|input_schema" src/uao`). A case that pinned an INVALID_INPUT category for a missing input
  would therefore describe behaviour the platform does not have. It will be added to the UAO-P11-009 entry in
  `active_changes.yaml` after PR #47 merges (both edit that entry). It is an open defect that needs a Work ID or CR
  from the owner (candidates: UAO-P04-010, UAO-P06-010 or UAO-P11-001, all
  NOT_STARTED).

## Baselines
`tools/eval_suite.py --baseline evaluation/baseline_digests.json`: rc 0, 12 of 12 match after the
builtin-json-validator digest was updated (eval-summary.txt). Only that digest changed, from the F12 case changes.
F10 changed no digest, so no existing check depended on loose equality. The note in `baseline_digests.json`
records this.

## Tests
- Evaluation tests: see pytest-evaluation-py3.14.log.
- All tests outside `tests/distributed`: 294 passed locally (Python 3.14.8, sandbox).

## Status
Fixed and tested by the implementer. Not yet independently reviewed. UAO-P11-009 stays IN_PROGRESS.

## Update onto main 34667d8 (after PR #45 and PR #47, F8)
- Merge of main into this branch. The only conflict was in `tests/test_evaluation_review_fixes.py`, where both
  sides appended tests at the same place; both blocks are kept unchanged.
- With F8 and F10/F12 together (Python 3.14.8, sandbox): evaluation tests (`test_evaluation.py`,
  `test_evaluation_scope.py`, `test_evaluation_review_fixes.py`) all passed; `PYTHONPATH=src
  tools/eval_suite.py --out <dir> --baseline evaluation/baseline_digests.json` gave rc 0 and all 12 digests match.
- The earlier logs in this folder are from the pre-merge head and are kept as they were.
