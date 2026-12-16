# Independent review protocol (UAO-P11-009)

UAO-P11-009's acceptance criterion requires independent review. The implementing agent cannot provide it:
every report it produces carries `review.status = PENDING_INDEPENDENT_REVIEW`, and this protocol is how a
reviewer who did not write the suite records one.

## Who
A person (or a separately operated reviewer) who did not author `evaluation/suites/` or
`src/uao/evaluation.py`, with the AI evaluation engineer role named in the roadmap. A
`self_review_by_implementing_agent` does not count.

## What to check
1. **Expected values**: recompute each `equals` / `number_close` / `regex` value from the operation
   contract, without running the tool, and record any disagreement.
2. **Coverage**: are the cases representative (normal, edge, unicode, error, false accept and false
   reject)? List missing cases.
3. **Metric validity**: run `pytest tests/test_evaluation.py -k "caught or consistency"` and confirm that
   the mutation tests fail the suite for wrong, accept-everything, off-by-one, non-deterministic, crashing
   and slow implementations.
4. **Replay**: run `python tools/eval_suite.py --out <dir> --git-sha <sha>` on a clean checkout and
   confirm that the digests equal `evaluation/baseline_digests.json`.
5. **Thresholds**: are the `acceptance` thresholds appropriate (latency budgets include process start-up)?
   This includes the sampling minimums (`min_pass_fraction`), the rubric `min_score`, the `reference_f1`
   cut-offs, the safety gate and the statistical `replay_tolerance`.
6. **Scope expansion (owner directive 2026-12-17)**:
   * the test-only fixtures are labelled as such, and no report claims real-provider quality;
   * the sampled cases' expected pass counts can be recomputed from the derived seeds;
   * a rubric with a required criterion cannot pass on score alone;
   * a non-human or forged label is refused, and a pending label never passes;
   * the authorization cases go through `PolicyEngine` and a denied call never reaches the capability;
   * the real-provider suite is `EXTERNALLY_GATED` and never `PASS`.
   Run `pytest tests/test_evaluation_scope.py`.

## Classification of a review
| classification | who | counts as |
|---|---|---|
| `self_review_by_implementing_agent` | the agent that wrote the engine or suites | never independent |
| `independent_agent_review` | a separate agent instance that did not author `src/uao/evaluation.py`, `evaluation/suites/`, `evaluation/fixtures/` or the tests, working from the repository only. It shares the platform and the GitHub account with the implementer. | independent of the author. **Not** a human review; whether it suffices for DONE is the owner's decision. |
| `independent_human_review` | a person who did not author the suite, with their own account | independent human review |

## How to record it
Add `evaluation/reviews/<date>_<reviewer>.md` in a pull request containing: the reviewer's identity and
role, the commit reviewed, the results of steps 1 to 5, findings, and a decision of ACCEPTED,
ACCEPTED_WITH_FINDINGS or REJECTED, plus the classification from the table above. The review is
`independent_human_review` only if the pull request is authored or approved by the reviewer's own account.
UAO-P11-009 is not DONE until such a file exists and the owner accepts it as meeting the acceptance criterion.
