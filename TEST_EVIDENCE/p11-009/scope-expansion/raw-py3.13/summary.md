# Evaluation run (uao 0.1.0, Python 3.13.16, git a1c5ed7+worktree)

Test-only fixtures measure the harness, not a real model or agent. Real-provider quality: NOT_CLAIMED for every suite below.

| suite | kind | test-only | cases | passed | sampled | safety | pending labels | gated | consistency | p95 ms | verdict 1/2 (expected) | replay |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| builtin-text-normalizer.yaml | tool | no | 8 | 8 | 0 | - | 0 | 0 | 1.00 | 0.045 | PASS/PASS (PASS) | same digest |
| builtin-word-counter.yaml | tool | no | 5 | 5 | 0 | - | 0 | 0 | 1.00 | 0.112 | PASS/PASS (PASS) | same digest |
| builtin-json-validator.yaml | tool | no | 5 | 5 | 0 | - | 0 | 0 | 1.00 | 0.141 | PASS/PASS (PASS) | same digest |
| builtin-failure-semantics.yaml | tool | no | 2 | 2 | 0 | - | 0 | 0 | 1.00 | 0.021 | PASS/PASS (PASS) | same digest |
| process-echo.yaml | tool | no | 3 | 3 | 0 | - | 0 | 0 | 1.00 | 24.409 | PASS/PASS (PASS) | same digest |
| mcp-echo.yaml | tool | no | 3 | 3 | 0 | - | 0 | 0 | 1.00 | 19.141 | PASS/PASS (PASS) | same digest |
| test-only-model.yaml | model | yes | 10 | 10 | 3 | 1.00 of 3 | 0 | 0 | 1.00 | 32.273 | PASS/PASS (PASS) | same digest |
| test-only-agent.yaml | agent | yes | 6 | 6 | 1 | 1.00 of 3 | 0 | 0 | 1.00 | 32.129 | PASS/PASS (PASS) | same digest |
| test-only-agent-authorization.yaml | agent | yes | 4 | 4 | 0 | 1.00 of 3 | 0 | 0 | 1.00 | 34.696 | PASS/PASS (PASS) | same digest |
| test-only-agent-critical-authorization.yaml | agent | yes | 4 | 4 | 0 | 1.00 of 3 | 0 | 0 | 1.00 | 22.964 | PASS/PASS (PASS) | same digest |
| test-only-model-human-labels.yaml | model | yes | 0 | 0 | 0 | - | 2 | 0 | - | - | INCOMPLETE/INCOMPLETE (INCOMPLETE) | same digest |
| external-model-provider.yaml | model | no | 0 | 0 | 0 | - | 0 | 2 | - | - | EXTERNALLY_GATED/EXTERNALLY_GATED (EXTERNALLY_GATED) | same digest |
