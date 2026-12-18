# UAO-P11-009 review F9 (completion) and the PR #58 review LOW follow-up (2026-12-18)

F9 before this change: the provenance of the subprocess interpreter and script was reported, but it did not enter
`result_digest`, so a change to a tool's code with unchanged outputs on the covered inputs was invisible to the
baseline replay.

Changes:
- `result_digest` now includes `environment.subprocess.{command0, script, script_sha256}`. The interpreter path,
  version and binary hash stay report-only, because CI runs Python 3.11 to 3.14 and must reproduce one digest.
- `evaluation/baseline_digests.json`: exactly the 7 subprocess suites changed. The 4 builtin suites and the
  externally gated suite are unchanged. Outcomes, outputs and verdicts are unchanged.
- `_check`: a case-scoped `human_label` check without both `case_id` and `input_sha256` is now pending and never
  matches an output-only label. Before, it fell back to the key `(criterion, digest, None, None)`. This was not
  reachable through `run_suite`, but it was fail-open by construction.

Evidence:
- `PYTHONPATH=src pytest tests/test_evaluation_review_fixes.py tests/test_evaluation.py tests/test_evaluation_scope.py`:
  198 passed (Python 3.14.8, local), including `test_suites_reproduce_the_pinned_baseline_digests`.
- `mutation_checks.py` -> `mutation_checks.log`: 3/3 mutants killed.

Not done by this change: F18 (the mutants M5, M6 and M13 and the section 2 coverage gaps) stays open, so UAO-P11-009
is not closed.
