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

## Response to the review on PR #61 (CHANGES_REQUESTED 6408077774)

- The code identity now covers every file the command names (`environment.subprocess.code_files`), not only
  `command[1]`: `python3 -u tool.py`, `python3 -m pkg.tool` (located on disk without importing it) and a
  directly executed script or binary (command0 itself is hashed when it is not a Python interpreter).
- `code_identity` is `VERIFIED` only when at least one file was hashed. Otherwise it is `UNVERIFIED`, and a
  `PASS` verdict is downgraded to `INCOMPLETE` (fail closed).
- `result_digest` binds `command0`, `code_files` and `code_identity`. The interpreter binary and its version stay
  report-only, so Python 3.11–3.14 reproduce one digest.
- Mutants: 8/8 killed (`mutation_checks.py`). Only pytest exit code 1 counts as a kill.
- The baseline was regenerated. The digests changed for the 7 subprocess suites only, and all 12 verdicts are
  unchanged.
- **Known limit, not closed:** modules that the named file imports (for example sibling helpers) are not hashed.
  Only the named entry files are. Covering the full import closure needs either an import-graph tool or
  sandbox-time tracing. It is recorded as `UNVERIFIED` coverage, not as done.
