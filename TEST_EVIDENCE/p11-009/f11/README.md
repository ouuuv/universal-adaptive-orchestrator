# UAO-P11-009, review finding F11 (structured rubric criteria)

Source: evaluation/reviews/2026-12-17_evaluation_reviewer.md, F11.

## Problem
Rubric text criteria (`contains_all`, `contains_any`, `not_contains`, `regex`, word counts, `reference_f1`) applied to a
structured value matched substrings of its JSON dump. The agent case `read-order-sampled` used
`contains_all ["ot.read_tag", "web.search"]` plus `not_contains ["write_setpoint"]` on `actions`, so a plan with an
unrequested extra action (reviewer mutant M4: `docs.write_report` appended when sampling), a renamed tool
(`web.search_v2`), an extra field or a duplicated action still passed.

## Fix
- `src/uao/evaluation.py`: new criteria `set_equals` (order-free multiset equality, items compared with `strict_equal`;
  optional `project` compares one key and requires it on every item) and `length` (item count of a list or object).
  The rubric `equals` criterion is evaluated on the value itself before any text handling.
  Positive text criteria on a non-string now fail with an explicit message instead of searching the JSON dump.
  `not_contains` on a structured value (a leak check, e.g. the model canary case) searches every key and every leaf,
  strings as they are and other scalars as their JSON text (`42`, `true`, `null`), so it rejects everything the old
  dump search rejected, and also a forbidden string the dump would have escaped (review of PR #52, LOW-1).
- Schema (both copies identical): kinds `set_equals` and `length`, property `project` (only with `set_equals`),
  `value` an array for `set_equals` and a non-negative integer for `length`.
- `evaluation/suites/test-only-agent.yaml`: `read-order-sampled` uses `set_equals` with the two exact actions and
  `length 2`. Same 6 cases; suite verdict still PASS.

## Baseline
Only `test-only-agent.yaml` changed digest (bcae3351... -> e94ef633...), because its suite file changed; the note in
`evaluation/baseline_digests.json` records why. The other eleven digests are unchanged (`eval-summary.txt`, 12/12 match,
runner exit 0). Case count stays 65.

## Tests and mutation
- `tests/test_evaluation_review_fixes.py`, `test_f11_*`: four agent mutants (M4 extra action, renamed tool, extra
  field, duplicated action) fail the case and the verdict; the unmutated agent passes; positive and negative unit
  tests for `set_equals`, `project`, `length`, text kinds on structures, structured `not_contains`; schema tests.
  `pytest-evaluation-py3.14.log`: 142 passed, 0 failed. Full local suite: exit 0 (py3.14).
- `mutation_checks.py`: 12 source mutants of the new logic, 12/12 killed (`mutation_checks.log`); the two added after
  the PR #52 review cover non-string scalars in `not_contains` and loose int/float comparison in `set_equals` (LOW-2).

## Not verified here
CI on Python 3.11-3.13 and PostgreSQL (runs on the PR). No independent review yet. F13-F18 and F9 remain open;
UAO-P11-009 stays IN_PROGRESS.
