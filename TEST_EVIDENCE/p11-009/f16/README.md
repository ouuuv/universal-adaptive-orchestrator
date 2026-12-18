# UAO-P11-009, review finding F16 (sampling threshold and classification boundaries)

Source: evaluation/reviews/2026-12-17_evaluation_reviewer.md, F16 (low): "the 0.7 / 20 threshold has a one-sample
margin, the Wilson lower bound is 0.53, and M3 (40 % vague) passes. Fix: gate on `wilson_lower_95 >=` a declared value,
or raise the samples to >= 50 and the threshold to 0.75. Add a boundary case for each classification label."

## Change
- `sampling.min_wilson_lower_95` (optional; schema number, `exclusiveMinimum: 0`, `maximum: 1`, both copies identical):
  a sampled case passes only if the pass fraction reaches `min_pass_fraction` **and** the Wilson 95 % lower bound
  reaches this value (inclusive). The report's `sampling` block records the declared value.
- `evaluation/suites/test-only-model.yaml`, `summarize-sampled-seeded`: 50 samples (was 20), `min_pass_fraction` 0.7,
  `min_wilson_lower_95` 0.56. Both mean at least 35 of 50 passes. The fixture gets 38/50 (pass fraction 0.76, Wilson
  lower 0.626): a margin of 3 samples, against 1 before. I did not take the reviewer's 0.75 alternative, because with
  these derived seeds it would leave a one-sample margin again (38/50 = 0.76).
- Three boundary cases, one per label: `classify-positive-boundary` (score +1), `classify-negative-boundary` (score -1),
  `classify-neutral-tie` (one positive and one negative word, score 0). The model suite now has 13 cases; total 68
  (was 65).

## What the gate can and cannot distinguish (binomial, 50 samples, needs >= 35)
True pass rate -> probability that the case passes: 0.5 -> 0.003; 0.6 -> 0.096; 0.7 -> 0.569; 0.75 -> 0.837;
0.8 -> 0.969; 0.9 -> 1.000. So a 40 %-failing model is rejected about 90 % of the time in general, and always with
these fixed seeds (M3 gets 24/50). A model only slightly worse than the fixture (0.7-0.75) is not reliably
distinguished. This measures the harness on a fixture, not a real model.

## Baseline
Only `test-only-model.yaml` changed digest (0fa04abb... -> f6cd75ce...), recorded in the note of
`evaluation/baseline_digests.json`. The other eleven are unchanged (`eval-summary.txt`: 12/12 match, exit 0).

## Tests and mutation
- `test_f16_*`: the reviewer's M3 (2 of 5 variants vague) fails the case (24/50) and the verdict. The Wilson gate rejects
  M3 where a pass fraction of 0.45 alone accepts it. The real fixture passes. The bound is inclusive at exactly
  `wilson_lower(38, 50)` and fails just above it. Four classification mutants (positive needs two words, negative needs
  two words, a tie becomes positive, a tie becomes negative) are each caught by a boundary case. Schema bounds are
  tested. `tests/test_evaluation_scope.py` is updated to the new counts (38/50, 13 cases, 10 deterministic).
- `pytest-evaluation-py3.14.log`: the three evaluation test files, 186 passed.
- `mutation_checks.py`: 4 source mutants (gate ignored, exclusive bound, gate replacing the pass fraction, declared
  value not reported): 4/4 killed (`mutation_checks.log`).

## Rerun on main 499fa09
After PR #55 (F13-F15) was squash-merged, this change was rebased onto main 499fa09 and all evidence was regenerated
there: mutation 4/4 killed, the three evaluation test files 186 passed (exit 0), `eval_suite --baseline` exit 0 with
12/12 matches.

## Not verified here
CI on Python 3.11-3.13. Independent review pending. F17, F18 and F9 remain open; UAO-P11-009 stays IN_PROGRESS.
