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

## How to record it
Add `evaluation/reviews/<date>_<reviewer>.md` in a pull request containing: the reviewer's identity and
role, the commit reviewed, the results of steps 1 to 5, findings, and a decision of ACCEPTED,
ACCEPTED_WITH_FINDINGS or REJECTED. The review is independent only if the pull request is authored or
approved by the reviewer's own account. Until such a file exists, UAO-P11-009 is not DONE.
