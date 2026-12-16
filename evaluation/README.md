# Evaluation suite (UAO-P11-009)

Versioned benchmark cases for capabilities, run through the normal connector contract.

| Part | Path |
|---|---|
| Engine and CLI (`python -m uao.evaluation run|compare`) | `src/uao/evaluation.py` |
| Suite schema (packaged copy identical) | `schemas/eval-suite.schema.json`, `src/uao/schemas/eval-suite.schema.json` |
| Benchmark suites (26 cases, 6 capabilities, 3 protocols) | `evaluation/suites/*.yaml` |
| Run all suites twice and compare | `tools/eval_suite.py --out DIR [--git-sha SHA]` |
| Pinned replay digests | `evaluation/baseline_digests.json` |
| Tests | `tests/test_evaluation.py` |
| Independent review protocol | `evaluation/REVIEW_PROTOCOL.md` |
| Evidence | `TEST_EVIDENCE/p11-009/` |

## Checks a case may use
`status`, `error_category`, `output_schema` (the manifest operation's output schema), `schema`, `equals`,
`contains`, `regex`, `number_close` (with tolerance), `max_latency_ms`. Paths are dotted (`echo.site.lines.1`).

## Quality metrics in every report
pass rate; weighted score (case weights; false accepts in the validator suite weigh 2); consistency rate
(all repeats give the same output hash); per-check-type and per-tag pass rates; non-success rate and error
categories; latency p50 / p95 / max (nearest rank, includes connector start-up for process and MCP). The
suite's `acceptance` block gives the thresholds; the verdict lists every threshold missed.

## Replay
`result_digest` covers the suite file hash, the manifest hash, the repeat count and per case the pass
result, the output hashes and the check outcomes. Latency is excluded because it does not reproduce.
`compare` and `tests/test_evaluation.py::test_suites_reproduce_the_pinned_baseline_digests` replay against
`baseline_digests.json`; CI runs it on Python 3.11 to 3.14.

## Limits (stated, not hidden)
* The registry has no agent or model capability today (`src/uao/seed.py` and `examples/capabilities/`
  contain tools only), so there are no agent or model cases yet. The engine is protocol-agnostic (it calls
  `Connector.invoke`), but checks for non-deterministic model output (rubrics, graded similarity, human
  labels) are not implemented. Planning-quality cases belong to UAO-P11-105 (hard dependency on P06-110).
* Expected values were written by hand by the implementing agent. One was wrong on the first run
  (finding E1 in the evidence). An independent review of the expected values is required and has not
  taken place.
* Single host, local subprocesses; no network capabilities, no load.
