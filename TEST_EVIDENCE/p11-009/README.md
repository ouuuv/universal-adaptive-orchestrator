# UAO-P11-009 — evaluation suite evidence

Status: **IN_PROGRESS** (not DONE). The owner decision of 2026-12-16 authorised the start only. The
acceptance criterion "benchmark cases, quality metrics, independent review" is two-thirds evidenced; the
independent review has not taken place.

## Environment
Single VM, 2 vCPU; Python 3.11.17 / 3.13.16 / 3.14.8 (uv-managed); uao 0.1.0; base commit `76319e4`.
The suite files were uncommitted at run time. Their SHA-256 values are in every report, and the pinned
digests are re-checked in CI.

## What was run
```
python tools/eval_suite.py --out TEST_EVIDENCE/p11-009/raw --git-sha "..."   # Python 3.13: run1 + run2 per suite
python tools/eval_suite.py --out <tmp> ...                                      # Python 3.11 and 3.14: summaries in raw-py3.11/, raw-py3.14/
python -m uao.evaluation run --suite evaluation/suites/builtin-text-normalizer.yaml \
    --manifest TEST_EVIDENCE/p11-009/mutation/normalizer-wired-to-uppercase.manifest.yaml --out mutation/...report.json
python -m uao.evaluation compare raw/builtin-text-normalizer.run1.json mutation/normalizer-wired-to-uppercase.report.json
```

## Results (raw/summary.md)
| suite | protocol | cases | passed | consistency | p95 ms | verdict run1/run2 | replay |
|---|---|---|---|---|---|---|---|
| builtin-text-normalizer | builtin | 8 | 8 | 1.00 | < 0.1 | PASS/PASS | same digest |
| builtin-word-counter | builtin | 5 | 5 | 1.00 | < 0.2 | PASS/PASS | same digest |
| builtin-json-validator | builtin | 5 | 5 | 1.00 | < 0.2 | PASS/PASS | same digest |
| builtin-failure-semantics | builtin | 2 | 2 | 1.00 | < 0.1 | PASS/PASS | same digest |
| process-echo | process-json-stdio | 3 | 3 | 1.00 | ~24 | PASS/PASS | same digest |
| mcp-echo | mcp | 3 | 3 | 1.00 | ~20 | PASS/PASS | same digest |

The digests are identical on Python 3.11, 3.13 and 3.14 and equal `evaluation/baseline_digests.json`.
Exact latencies are in `raw/summary.json`; they are not reproducible and are not part of the digest.

**Discrimination (mutation):** the normalizer manifest wired to the uppercase implementation scores 1/8
(the case that still passes is the unsupported-operation case), with verdict FAIL. `compare` reports a
different digest (exit 1). `tests/test_evaluation.py` additionally fails an accept-everything validator
(the weighted score 0.25 is below the pass rate 0.40), an off-by-one counter (0/5), a non-deterministic
tool (consistency 0, verdict FAIL although every check passes), a crashing tool (measured as
`HARNESS_EXCEPTION`, not a harness crash) and a slow tool (latency check and p95 threshold).

## Findings
- **E1 (fixed, suite authoring):** on the first run, `builtin-word-counter/irregular-whitespace` failed. The
  hand-written expected `characters` value was 19, but the text has 18 characters. The tool was right and
  the expectation was wrong; it is fixed with a comment. This is exactly what the independent review of
  expected values must catch, and it shows that self-authored expectations are not enough.
- **E2 (open, scope):** there are no agent or model capabilities in the registry, so there are no agent or
  model cases. There are no rubric, graded-similarity or human-label checks for non-deterministic output.
  The roadmap title asks for an evaluation set "for agents and models".
- **E3 (open, acceptance):** independent review is pending; see `evaluation/REVIEW_PROTOCOL.md`.

## Limits
Single host; local subprocesses only; no network capabilities; no load. The latency thresholds are loose
budgets, not SLOs. Classification of this evidence: `self_review_by_implementing_agent`.
