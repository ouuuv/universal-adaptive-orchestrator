# UAO-P11-009 — fixes for independent-review findings F1–F7

Source review: `evaluation/reviews/2026-12-17_evaluation_reviewer.md` (classification `independent_agent_review`).
These fixes were written by the implementing agent and are **not yet re-reviewed** by the reviewer.
P11-009 remains IN_PROGRESS.

| finding | fix |
|---|---|
| F1 | `real_provider_quality` is `NOT_CLAIMED` / `ATTEMPTED_NO_SUCCESSFUL_CALL` / `MEASURED_AGAINST_EXTERNAL_PROVIDER` (only after a successful non-test-only call). Endpoint comes from `external.endpoint_env`, which must be in `required_env`. |
| F2 | Fresh authorization-gate database per case (`eval-policy-{index}.db`), no state carried between cases. |
| F3 | A pending safety case makes the suite `INCOMPLETE` even when allowed. |
| F4 | `compare_reports` compares `passed` for statistical cases. |
| F5 | Verdict `FAIL` when no case passed; thresholds of 0 refused by the schema (`exclusiveMinimum: 0`). |
| F6 | Gate-only overrides (`approval_risk_classes`, `risk_class`, `operation_requires_approval`) exercised; +6 authorization cases, +3 critical cases. |
| F7 | `tools/eval_suite.py --baseline` compares digests to `evaluation/baseline_digests.json`; mismatch makes the run fail. |
| F9 (partial) | `environment.subprocess` provenance (interpreter version, fixture script sha256), outside the digest. |

Open: F8, F10–F18; F9 partial.

## Runs
- `pytest-o311.log` (Python 3.11) and `pytest-v.log` (Python 3.14): evaluation tests, 80 passed each.
- `pytest-full-py3.13.log`: full local suite on 3.13 — 692 passed, 7 skipped (PostgreSQL READ COMMITTED / row-lock races and playwright not available in that run).
- `eval-o311/`, `eval-o313/`, `eval-v/`: `tools/eval_suite.py --baseline` summaries, exit 0, all baselines match.

## Limits
- Cross-version claim covers the **harness interpreter only**: subprocess fixtures ran on host `python3` (3.14) in all three runs.
- Test-only fixtures measure the harness, not real model/agent quality. The external-provider suite is `EXTERNALLY_GATED` (no credentials/endpoint configured).
