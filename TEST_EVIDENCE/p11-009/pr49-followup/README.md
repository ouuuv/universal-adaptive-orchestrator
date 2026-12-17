# UAO-P11-009: follow-up to the independent review of PR #49 (MEDIUM-1, MEDIUM-2, LOW-2, LOW-3)

Source: independent_agent_review of PR #49 on `e2d1085` (agent, not human; not the author):
https://github.com/ouuuv/universal-adaptive-orchestrator/pull/49#issuecomment-7821209384
Base `main` = `dd9fb2b` (PR #49 merged). Python 3.14.8, local sandbox.

## Changes
- MEDIUM-1: a dangling or remote `$ref` (for example `{"$ref": "#/nope"}`) passes `check_schema` and used to crash
  inside `iter_errors` (HARNESS_EXCEPTION in the harness). `src/uao/connectors/builtin.py` `_validate_json` now
  turns `referencing.exceptions.Unresolvable` into `ConnectorError(INVALID_INPUT)`. Remote references are not fetched since
  the PR #50 review fix below. (The first version of this README said "never fetched" at `173a04a`; that was
  wrong, see the correction.) New suite case `unresolvable-ref-rejected` (weight 2).
- MEDIUM-2: `payload.get("schema") or {}` turned the boolean schema `false` (reject everything) into accept-all,
  a false accept. Now only an absent `schema` means no constraints. A present value is used as given: `false`
  rejects, `true` and `{}` accept, and `0`, `""`, `[]`, `null` or `1.5` are INVALID_INPUT (check_schema rejects
  them). Note: the operation's declared input_schema requires `schema` to be an object, so on a platform that
  enforced input_schema `false` would already be refused; it is not enforced (see LOW-3), and the builtin must not
  silently accept everything either way.
- LOW-2: in both copies of `eval-suite.schema.json` (byte-identical) a rubric criterion may carry `numeric` only
  when `kind` is `equals`.
- LOW-3: the "missing required input" case that the reviewer asked for is still not added, because the platform
  does not enforce operation `input_schema` on any execution path (`ValidationEngine.validate_input` is never
  called; `distributed/worker.py` also does not apply `output_schema`). This is now recorded in the UAO-P11-009
  `blocked_by` entry of `roadmap/active_changes.yaml` as a platform defect that needs the owner's Work ID or CR
  decision. It is not fixed here.
- Roadmap correction: the UAO-P11-009 evidence said "12 suites, 54 cases". 54 was the count on `81e57ce` (the scope
  expansion that was reviewed); PR #42 added 9 authorization cases (63) without updating the entry, PR #49 added
  one (64) and this change adds one (65). Counted from `evaluation/suites/*.yaml` at each commit. The entry also
  gains the F10/F12 evidence that PR #49 did not write into the roadmap.

## Correction after the independent review of PR #50 on `173a04a` (CHANGES_REQUESTED)
Review: https://github.com/ouuuv/universal-adaptive-orchestrator/pull/50#issuecomment-7822340498 (independent_agent_review,
not human).
- HIGH (SSRF): at `173a04a` a remote `$ref` WAS fetched. `Draft202012Validator(schema)` without `registry=` uses the
  default jsonschema registry, whose retriever calls `urlopen`; the reviewer saw `GET /internal/s.json` on a local
  server and the fetched schema was applied. The old test did not discriminate: the patched socket raised
  AssertionError inside the retriever, referencing re-raised it as Unretrievable (an Unresolvable), and the test
  passed. Fix: the validator is built with `registry=referencing.Registry()` (no retriever), so a remote `$ref` is
  Unresolvable and INVALID_INPUT; the bundled metaschemas still resolve. Tests: the socket/urlopen patches now record
  attempts and the test asserts none were made; `test_pr50_h1_remote_ref_is_not_fetched_from_a_live_server` counts
  requests on a real local HTTP server and asserts zero.
- MEDIUM: `{"$ref": "#"}` (RecursionError) and `{"minimum": 5, "$ref": "#/minimum"}` (TypeError) pass check_schema
  and crashed with HARNESS_EXCEPTION. Both are now INVALID_INPUT (`test_pr50_m1_*`, 3 schemas including a two-step
  cycle). The TypeError catch covers only `iter_errors` on a schema that already passed check_schema.
- LOW (pre-existing): a declared `$schema` is honoured via `jsonschema.validators.validator_for` (default 2020-12),
  so draft-07 array-form `items` works (`test_pr50_l1_declared_draft07_is_honoured`).
- Mutations, each reverted (local): dropping `registry=` fails 2 tests; not catching RecursionError fails 2; not
  catching TypeError fails 1; always using 2020-12 fails 1.
- Evaluation tests after the fix: 132 passed (log since replaced by the 140-test run of the second correction). `eval_suite.py`: rc 0, 12 of 12 digests
  match, so no baseline changed in this correction (eval-summary.txt was regenerated).
- Not reproduced: the intermittent `test_site_partition_store_and_forward_completes_offline[sqlite]`; the reviewer
  ran it 5/5 passed. It stays an open observation.

## Second correction after the re-review of PR #50 on `b58a599` (CHANGES_REQUESTED)
Review: https://github.com/ouuuv/universal-adaptive-orchestrator/pull/50#issuecomment-7822602254 (independent_agent_review,
not human).
- MEDIUM-1 (regression introduced at `b58a599`): `validator_for` ran on any dict, so `{"$schema": []}` or `{}`
  (unhashable, TypeError) and `{"$schema": 5}` (AttributeError) crashed; at `173a04a` they were INVALID_INPUT. Now
  `validator_for` is used only when `$schema` is a string; other values reach the 2020-12 check_schema and are
  INVALID_INPUT (`test_pr50_rr_m1_non_string_dollar_schema_is_invalid_input`, 5 values).
- MEDIUM-2: a `$ref` to a string or list (`{"$comment": "x", "$ref": "#/$comment"}`, `{"required": ["a"], "$ref":
  "#/required"}`) raised an uncaught AttributeError. `iter_errors` now catches `(TypeError, AttributeError,
  OverflowError)` with the neutral message "schema could not be applied: <type>: <msg>" (reviewer's recommendation 3).
- LOW-4: the RecursionError message no longer claims a `$ref` cycle; it names a cycle or a too-deeply nested document.
- LOW-5 (pre-existing): `multipleOf: 0.1` against `10**400` (OverflowError) is INVALID_INPUT, same test.
- Info-6, not changed: an unknown string `$schema` still falls back to 2020-12 (jsonschema's `validator_for`
  default); recorded here as a known behaviour.
- Mutations, each reverted (local): dropping the string check fails 4 tests; not catching AttributeError fails 2;
  not catching OverflowError fails 1.
- Evaluation tests: 140 passed (pytest-evaluation-py3.14.log). `eval_suite.py`: rc 0, 12 of 12 match, no baseline
  change (eval-summary.txt regenerated).

## Tests (tests/test_evaluation_review_fixes.py, test_pr49_*; tests/test_evaluation.py)
- `test_pr49_m1_unresolvable_ref_is_invalid_input_not_a_crash` (3 schemas: local dangling, remote, nested),
  `test_pr49_m1_suite_has_the_unresolvable_ref_case`.
- `test_pr49_m2_false_schema_rejects_and_absent_schema_accepts`, `test_pr49_m2_non_schema_values_are_invalid_input`
  (5 values).
- `test_pr49_l2_rubric_numeric_only_on_equals` (equals accepted; contains_all and reference_f1 rejected).
- `test_accept_everything_validator_is_caught_and_weighted` updated for 7 cases: five false accepts at weight 2,
  so pass_rate 2/7 and weighted_score 2/12.
- Mutations, each reverted after the run (local): putting `or {}` back fails the MEDIUM-2 tests; catching another
  exception instead of `Unresolvable` fails the MEDIUM-1 tests; restoring the schema from `main` fails the LOW-2
  rejection cases.
- Evaluation tests at `173a04a`: 127 passed (log since replaced by the 132-test run above).

## Baselines
`PYTHONPATH=src tools/eval_suite.py --out <dir> --baseline evaluation/baseline_digests.json`: rc 0, all 12 digests
match (eval-summary.txt). `builtin-json-validator` changed `e872620c...` -> `9596356c...` because the case
`unresolvable-ref-rejected` was added; the other eleven digests are unchanged. The reason is also in the
baseline file's note.

## Observed, not caused by this change
In one full local run (while three reviewer agents were running test suites on the same machine),
`tests/distributed/test_cluster_processes.py::test_site_partition_store_and_forward_completes_offline[sqlite]`
failed once, and once more in three isolated runs. It passed 5/5 on `main` and 5/5 on this branch once the load
stopped. Its output was not saved, so the cause is not known; it does not use the json-validator. If CI shows it,
the assertion will be recorded and it will be handled as a separate defect.

## Status
UAO-P11-009 stays IN_PROGRESS 70%. F11 and F13-F18 are open; F9 is partial.
