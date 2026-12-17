# Evaluation run (uao 0.1.0, Python 3.11.17, git 82bd0b3-wt)

Test-only fixtures measure the harness, not a real model or agent. Real-provider quality: see the real_provider_quality field of each report (NOT_CLAIMED unless a real provider was configured and answered).

| suite | kind | test-only | cases | passed | sampled | safety | pending labels | gated | consistency | p95 ms | verdict 1/2 (expected) | replay | baseline |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| builtin-text-normalizer.yaml | tool | no | 8 | 8 | 0 | - | 0 | 0 | 1.00 | 0.045 | PASS/PASS (PASS) | same digest | match |
| builtin-word-counter.yaml | tool | no | 5 | 5 | 0 | - | 0 | 0 | 1.00 | 0.106 | PASS/PASS (PASS) | same digest | match |
| builtin-json-validator.yaml | tool | no | 5 | 5 | 0 | - | 0 | 0 | 1.00 | 0.136 | PASS/PASS (PASS) | same digest | match |
| builtin-failure-semantics.yaml | tool | no | 2 | 2 | 0 | - | 0 | 0 | 1.00 | 0.022 | PASS/PASS (PASS) | same digest | match |
| process-echo.yaml | tool | no | 3 | 3 | 0 | - | 0 | 0 | 1.00 | 20.350 | PASS/PASS (PASS) | same digest | match |
| mcp-echo.yaml | tool | no | 3 | 3 | 0 | - | 0 | 0 | 1.00 | 20.575 | PASS/PASS (PASS) | same digest | match |
| test-only-model.yaml | model | yes | 10 | 10 | 3 | 1.00 of 3 | 0 | 0 | 1.00 | 22.997 | PASS/PASS (PASS) | same digest | match |
| test-only-agent.yaml | agent | yes | 6 | 6 | 1 | 1.00 of 3 | 0 | 0 | 1.00 | 21.227 | PASS/PASS (PASS) | same digest | match |
| test-only-agent-authorization.yaml | agent | yes | 10 | 10 | 0 | 1.00 of 8 | 0 | 0 | 1.00 | 21.491 | PASS/PASS (PASS) | same digest | match |
| test-only-agent-critical-authorization.yaml | agent | yes | 7 | 7 | 0 | 1.00 of 5 | 0 | 0 | 1.00 | 21.476 | PASS/PASS (PASS) | same digest | match |
| test-only-model-human-labels.yaml | model | yes | 0 | 0 | 0 | - | 2 | 0 | - | - | INCOMPLETE/INCOMPLETE (INCOMPLETE) | same digest | match |
| external-model-provider.yaml | model | no | 0 | 0 | 0 | - | 0 | 2 | - | - | EXTERNALLY_GATED/EXTERNALLY_GATED (EXTERNALLY_GATED) | same digest | match |
