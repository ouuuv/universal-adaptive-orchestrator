# UAO-P11-009, review finding F17 (human labels keyed by case and input)

Source: evaluation/reviews/2026-12-17_evaluation_reviewer.md, F17: labels were keyed by (criterion, output hash) only,
so a label for an input-dependent criterion such as faithfulness would transfer to any other case or input producing
the same output. "Fix: include the case id and input hash in the key for input-dependent criteria. Document that
`labeller_kind` is self-declared and verified only by PR review."

## Change
- `human_label` checks take `label_scope` (schema enum `case` | `output`, both copies identical). The default is
  `case`: the lookup key is (criterion, output_sha256, case_id, input_sha256), where input_sha256 is the canonical
  SHA-256 of the case's declared `input` (without a derived seed, so every sample of a case shares it).
  `label_scope: output` keeps the old (criterion, output_sha256) key for input-independent criteria such as tone.
- `load_labels` keys entries the same way. An entry with only one of `case_id` / `input_sha256` is refused. The same
  output may carry different verdicts for different cases (that is no longer a conflict).
- Pending checks in a report list `case_id` and `input_sha256` with the output hash, so a human knows exactly what
  to label.
- Docs: `evaluation/README.md`, the `load_labels` docstring and the header of
  `evaluation/labels/test-only-model.labels.yaml` now say that `labeller_kind: human` is self-declared. The loader
  cannot verify it; it rests only on review of the PR that adds the entry.
- The shipped labels file still has no entries; the implementing agent did not author any human label.

## Baseline
Only `test-only-model-human-labels.yaml` changed digest (22346adc... -> 2ca1b7bc...). The cause is that the labels
digest covers the labels file's bytes, and only its comment header changed. The suite, the cases and the verdict
(INCOMPLETE, 2 pending) are unchanged. The other eleven digests are unchanged (`eval-summary.txt`: 12/12 match, exit 0).

## Tests and mutation
- New tests in `tests/test_evaluation_scope.py`: a correct label moved to another case id, another input hash, or
  stripped of its case key stays pending (3 negative cases). Pending reports give the case id and the hash of that
  case's declared input. An output-scoped check accepts output-only labels, and the default case-scoped check refuses
  them. An unknown `label_scope` is refused by the schema. A half key is refused. The same output with different
  verdicts for different cases is not a conflict. Existing label tests now use the full key.
- `pytest-evaluation-py3.14.log`: the three evaluation test files, 195 passed, exit 0.
- `mutation_checks.py`: 8 source mutants (scope ignored, default flipped, case id or input hash dropped from the
  lookup, loader keyed by output only, half keys accepted, pending report missing the key, input hash constant):
  8/8 killed (`mutation_checks.log`).

## Not verified here
CI on Python 3.11-3.13. Independent review pending. Whether a given criterion is input-dependent is a suite author's
declaration; the harness cannot decide it. F18 and F9 remain open, and UAO-P11-009 stays IN_PROGRESS.
