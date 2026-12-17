# UAO-P11-009, finding F8: the platform's output-schema rule applies to every invocation

Source: evaluation/reviews/2026-12-17_evaluation_reviewer.md, F8 (medium). The platform (`src/uao/delegation.py`)
rejects a succeeded envelope whose output violates the operation's `output_schema` (OutputInvalid; the task fails).
The harness checked this only for cases that asked for an `output_schema` check.

## Change
`src/uao/evaluation.py` `_platform_output_check` runs after every real invocation (not after authorization-gate
decisions, where nothing was invoked). It uses the platform's `ValidationEngine`. A violating output becomes
`status: failed`, `error.category: OUTPUT_INVALID` and `output: null`, the same as on the platform.

## Tests (tests/test_evaluation_review_fixes.py)
- `test_f8_output_violating_the_declared_schema_fails_even_without_an_output_schema_check`: the word-counter
  case `repeated-words-case-insensitive` has no output_schema check. With an operation schema that requires a
  field the tool never produces, every attempt is OUTPUT_INVALID and the verdict is FAIL.
- `test_f8_conforming_output_is_unchanged`, `test_f8_uses_the_platform_validation_engine`.
- Mutation: replacing the call with `pass` makes the first test fail (verified locally).
- Evaluation tests: 94 passed (pytest-py3.14.log).

## Review
- independent_agent_review APPROVE on `c1df4eb` (round 7; agent review, not human). The reviewer's probe
  required an impossible output field on every target. Every model and agent attempt that was invoked became
  OUTPUT_INVALID, while gate decisions (AUTHORIZATION, needs_approval) were unchanged.
- Its LOW finding (no test for a model target or the gate path) is addressed by
  `test_f8_model_target_output_is_checked_too` and `test_f8_gate_decisions_keep_their_status`.
- The approval on `c1df4eb` predates those two tests and does not count for the current head. A new
  independent_agent_review of `4fd2392` (agent, not human; not the author) gave APPROVE with three LOW findings
  (test count, stale approval citation, missing `--out` in the command), fixed in the following commit:
  https://github.com/ouuuv/universal-adaptive-orchestrator/pull/47#issuecomment-7820637149

## Baselines
`tools/eval_suite.py --out <dir> --baseline evaluation/baseline_digests.json`: rc 0, all 12 digests match (eval-summary.txt).
Every existing tool output already conformed to its declared schema, so no digest changed.

## Status
F8 fixed and tested; independent_agent_review APPROVE on 4fd2392 (not human). UAO-P11-009 stays IN_PROGRESS.
F10–F18 are open and F9 is partial.
