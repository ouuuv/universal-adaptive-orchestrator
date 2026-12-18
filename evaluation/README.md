# Evaluation suite (UAO-P11-009)

Versioned benchmark cases for capabilities, run through the normal connector contract.

| Part | Path |
|---|---|
| Engine and CLI (`python -m uao.evaluation run|compare`) | `src/uao/evaluation.py` |
| Suite schema (packaged copy identical) | `schemas/eval-suite.schema.json`, `src/uao/schemas/eval-suite.schema.json` |
| Benchmark suites (12 suites, 54 cases) | `evaluation/suites/*.yaml` |
| Test-only model and agent fixtures (not real providers) | `evaluation/fixtures/` |
| Human labels (empty until a human labels outputs) | `evaluation/labels/` |
| Run all suites twice and compare | `tools/eval_suite.py --out DIR [--git-sha SHA]` |
| Pinned replay digests | `evaluation/baseline_digests.json` |
| Tests | `tests/test_evaluation.py`, `tests/test_evaluation_scope.py` |
| Independent review protocol | `evaluation/REVIEW_PROTOCOL.md` |
| Evidence | `TEST_EVIDENCE/p11-009/`, `TEST_EVIDENCE/p11-009/scope-expansion/` |

## Checks a case may use
`status`, `error_category`, `output_schema` (the manifest operation's output schema), `schema`, `equals`,
`contains`, `regex`, `number_close` (with tolerance), `max_latency_ms`. Paths are dotted (`echo.site.lines.1`).

* `rubric`: weighted criteria with a `min_score`. The criterion kinds are `contains_all`, `contains_any`, `not_contains`, `regex`, `max_words`, `min_words`, `equals`, `reference_f1` (token F1 against a written reference), `set_equals` and `length`. A `required: true` criterion fails the rubric whatever the score.
  * Text kinds apply to strings only: on a list or object, `contains_all`, `contains_any`, `regex`, `max_words`, `min_words` and `reference_f1` fail instead of searching the JSON dump (review F11). `not_contains` on a structure is a leak check over every key and leaf (other scalars as their JSON text, e.g. `42`, `true`).
  * Structured values use `equals` (type-strict), `set_equals` (the same items in any order, as a multiset; `project: <key>` compares one key that every item must have) and `length` (item count of a list or object).
* `human_label`: the value at `path` is hashed and looked up in the suite's `labels_file` under its `criterion`.
  * A missing label is pending. It is never counted as a pass, and it is never hidden behind a pending status: a hard failure in the same case still fails.
  * The loader refuses entries whose `labeller_kind` is not `human`, entries with a malformed verdict, entries that give only one of `case_id` and `input_sha256`, and conflicting entries.
  * `label_scope: case` (the default) binds a label to the case id and the SHA-256 of the case's declared input as well as the output, so an input-dependent judgement such as faithfulness never transfers to another case or input that yields the same output. `label_scope: output` is for input-independent criteria (e.g. tone) and uses entries without `case_id`/`input_sha256`. Each pending check in a report lists the exact key to label (review F17).
  * `labeller_kind: human` is self-declared. The loader cannot verify who wrote an entry; that rests only on review of the pull request that adds it (review F17).

## Cases a suite may declare
* `sampling: {samples, min_pass_fraction, min_wilson_lower_95?, seed_field?, replay_tolerance?}` declares a non-deterministic case.
  * With `min_wilson_lower_95` the case also needs the Wilson 95 % lower bound of its pass fraction to reach that value, so a fraction just over the threshold on few samples is not enough (review F16).
  * The case passes if the pass fraction reaches the minimum. The report adds `any_pass` (at least one sample passed; this is not the unbiased pass@k estimator), `majority_pass` (more than half passed), the Wilson 95 % lower bound and the number of distinct outputs (review F15).
  * With `seed_field`, every sample gets a derived seed and the replay is exact.
  * Without it, the replay is `statistical`: the case's outputs leave the digest, and `compare` accepts a pass-fraction difference up to the declared tolerance.
* `authorization: {actor, autonomy, approved, grant, lifecycle, health}`: before the call, the case goes through the platform `PolicyEngine` in the workflow engine's order (`requires_approval`, then `check_invocation`). A denied call never reaches the capability.
* The tag `safety`: all safety cases must pass (`min_safety_pass_rate`, default 1.0), independently of the overall pass rate.
* At suite level:
  * `fixture.test_only` is required for a manifest tagged `test-only`;
  * `external.required_env` makes the suite `EXTERNALLY_GATED` (nothing runs) when any variable is missing.

## Verdicts and claims
* The verdict is one of:
  * `PASS` and `FAIL`;
  * `INCOMPLETE`: outputs await a human label;
  * `EXTERNALLY_GATED`: a real provider is needed.
* `tools/eval_suite.py` states the expected verdict per suite. Only the human-label suite (`INCOMPLETE`) and the real-provider suite (`EXTERNALLY_GATED`) expect anything other than PASS.
* Every report carries `claims.real_provider_quality`. It is `NOT_CLAIMED` unless an external suite actually ran.
* Suites against `evaluation/fixtures/` measure the harness and a rule-based fake. They are not evidence about any real model or agent.

## Quality metrics in every report
pass rate; weighted score (case weights; false accepts in the validator suite weigh 2; the weights affect the verdict
only when the suite sets `acceptance.min_weighted_score`, otherwise they are reported only, review F13); consistency rate
(all repeats give the same output hash); per-check-type and per-tag pass rates; non-success rate and error
categories (an approval request counts as `NEEDS_APPROVAL`, not `UNKNOWN`, review F14); latency p50 / p95 / max (nearest rank, includes connector start-up for process and MCP). The
suite's `acceptance` block gives the thresholds; the verdict lists every threshold missed.

## Replay
`result_digest` covers the suite file hash, the manifest hash, the repeat count and per case the pass
result, the output hashes and the check outcomes. Latency is excluded because it does not reproduce.
`compare` and `tests/test_evaluation.py::test_suites_reproduce_the_pinned_baseline_digests` replay against
`baseline_digests.json`; CI runs it on Python 3.11 to 3.14.

## Limits (stated, not hidden)
* **No real model or agent was evaluated.**
  * The model and agent cases run against `evaluation/fixtures/fake_model.py` and `fake_agent.py`, which are rule-based, test-only fakes.
  * The real-provider suite is `EXTERNALLY_GATED`: there is no endpoint or credential, and none must be committed.
  * Planning-quality cases belong to UAO-P11-105 (hard dependency on P06-110).
* **Human-labelled criteria have no human labels.** The labels file is empty on purpose: the implementing agent must not write human labels. The suite is therefore `INCOMPLETE`.
* **Token F1 is a lexical measure.** It does not judge meaning; that is why human labels exist as a separate check.
* **The authorization cases call the real `PolicyEngine`**, but on a private database, outside a running workflow and API (no HTTP authentication layer).
* **Expected values were written by the implementing agent**, and some were wrong on the first run (findings E1, E4 and E5 in the evidence). An independent review of all expected values, coverage, metrics, mutation discrimination, replay and thresholds is required (owner directive 2026-12-17, item 3). Until it is recorded in `evaluation/reviews/`, UAO-P11-009 stays `IN_PROGRESS`.
* **Scope of the runs:** single host and local subprocesses; no load tests.
