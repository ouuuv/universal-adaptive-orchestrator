# UAO-P06-111 — operation contract enforced on every execution path

Registered by CR-0007 (`roadmap/decisions/2026-12-18_CR-0007_REGISTER_UAO-P06-111.md`). Origin: PR #49 review LOW-3,
recorded in the UAO-P11-009 entry by PR #50. This is a platform fix and is **separate** from UAO-P11-009; it does not
change or close any P11-009 criterion.

## Defect (re-proved on `main` 6fa67ea before the change)

`rg -n "validate_input|connector.invoke|\.invoke\(" src/uao` showed:

| Path | Call site | input_schema | output_schema |
|---|---|---|---|
| single-node delegation | `src/uao/delegation.py` `DelegationEngine.invoke` | never checked | checked on success |
| distributed worker | `src/uao/distributed/worker.py` `Worker._execute` | never checked | never checked |
| importer isolation test | `src/uao/importer.py` `Importer.test_in_isolation` | never checked | never checked |
| evaluation harness | `src/uao/evaluation.py` | out of scope here (UAO-P11-009) | checked since F8 (PR #47) |

`ValidationEngine.validate_input` existed but had no caller. `health()` calls (api.py, cli.py, seed.py) are not
invocations. A worker step submitted without the required `text` for `uao.builtin.uppercase.transform` succeeded
(`tests/distributed/test_cluster_processes.py::test_outbox_webhook_retries_then_dlq_and_replay` relied on that).

## Change

- `src/uao/validation.py`: `schema_errors`, `check_operation_input`, `check_operation_output`. Schemas are checked
  with `check_schema` and applied with an empty `referencing.Registry()` (a remote `$ref` is never fetched). An
  unusable schema (invalid, unresolvable `$ref`, `$ref` cycle) is a contract error, never a crash:
  input side → `ValidationError` (INVALID_INPUT); output side → the output is not accepted (OUTPUT_INVALID).
  An operation not declared in the manifest is left to the connector (UNSUPPORTED_OPERATION, unchanged).
- `delegation.py`: input checked right after the policy check, before the idempotency cache and before the connector
  is created; output check uses the same helper.
- `distributed/worker.py`: input checked before the effect ledger `begin` and before `invoke` (failure report
  INVALID_INPUT, `retryable: false`, `effect_unknown: false`); output checked on every success and on a ledger
  replay (`already_applied`). For a non-idempotent step the effect ledger is still finished as `applied` (the effect
  happened), then the result is reported as OUTPUT_INVALID, `retryable: false`, `effect_unknown: false`.
- `importer.py`: input checked before the quarantined process starts; an output that violates output_schema makes
  the isolation test `failed` (category OUTPUT_INVALID) and the capability stays INSPECTED.
- `tests/distributed/test_cluster_processes.py`: the DLQ test's second workflow now carries a valid input; the test is
  about webhook DLQ/replay, not about step input.

## Tests

`tests/test_schema_enforcement.py` — 23 tests (`pytest-schema-enforcement-py3.14.log`): missing field, wrong type,
unusable schema (invalid, dangling `$ref`, `$ref` cycle), remote `$ref` against a local HTTP server with zero requests,
and per path: no connector invocation / no ledger entry on a bad input, OUTPUT_INVALID on a bad output, ledger replay
held to the output schema, isolation test keeps INSPECTED.

Mutation checks (`mutation_checks.sh` → `mutation-checks.log`): each of the 9 enforcement points removed one at a
time, plus connector creation moved before the input check; **10/10 killed**.

Full suite locally (Python 3.14.8, SQLite, single host): all tests outside `tests/distributed` pass; in
`tests/distributed` the only failure before the test fix above was the DLQ test that relied on the defect.
PostgreSQL runs only in CI (`distributed-postgres`); a local SQLite run is not evidence for PostgreSQL.

## Percent method (status entry: IN_PROGRESS 88)

Eight deliverables, equal weight; 7 done = 7/8 = 87.5 %, rounded to 88:
1. defect re-proved on every call path - done; 2. input enforced on delegation, worker and isolation test - done;
3. output enforced on the same paths, including ledger replay - done; 4. positive and negative tests - done;
5. mutation checks (now 10/10) - done; 6. PostgreSQL run of the distributed tests - done (CI `distributed-postgres` on
PR #53); 7. independent review on the final head - done (`independent_agent_review` APPROVE on a2a0b6e, PR #53; an
agent review, not a human one; the follow-up change below is reviewed on its own PR); 8. owner acceptance - pending.
A merged PR does not by itself make this item DONE.

## Follow-up after PR #53 (review LOW-1)

`distributed/worker.py` created the connector before the input check. Constructors have no side effect today, but the
order now matches `delegation.py`: manifest parsed, input checked, then the connector is created. The worker bad-input
test asserts that no connector was created, and `mutation_checks.sh` has a tenth mutant that creates it first.

## Not done / limits

- UAO-P05-002 (manifest parser) should reject an unusable schema at registration; not part of this item.
- The evaluation harness input side stays with UAO-P11-009 (a missing-required-input case can now be added there).
- `test_in_isolation` still reports `passed` for a non-`succeeded` envelope status that does not raise; pre-existing,
  recorded, not changed here.
- Review: `self_review_by_implementing_agent` only until an independent review is recorded on the final head.
