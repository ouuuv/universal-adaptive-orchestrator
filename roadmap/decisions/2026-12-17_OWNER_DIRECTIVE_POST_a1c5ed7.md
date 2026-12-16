# Owner directive after a1c5ed7

- **Date:** 2026-12-17, 00:00 (+03).
- **Source:** the owner's message to the implementing agent in the execution session; the text is reproduced below as received.
- **Context:** `main` at `a1c5ed7` (PR #37). The preceding decisions are in [`2026-12-16_CR-0006-D1_OWNER_DECISIONS.md`](2026-12-16_CR-0006-D1_OWNER_DECISIONS.md).

## Text as received

```text
OWNER DIRECTIVE — POST a1c5ed7

REPOSITORY:
ouuuv/universal-adaptive-orchestrator

1. UAO-P00-001:
OWNER EXPLICITLY APPROVES CLOSURE.
Set DONE / 100%.
Attach docs/02 sections 1–6 and the owner
decision record as evidence.
Create a separate PR.
Do not close any other Work ID in this PR.

2. UAO-P11-009:
Keep IN_PROGRESS.
Do not mark DONE.

Expand the evaluation suite to include:
- test-only model capability fixtures;
- test-only agent capability fixtures;
- non-deterministic output evaluation support;
- reference-based rubrics and human-labelled criteria;
- safety and authorization cases.

Do not claim real-provider model quality
from deterministic fixtures.
Keep unavailable external provider tests
explicitly externally_gated.

3. INDEPENDENT REVIEW:
After scope expansion, obtain an independent reviewer
who did not author the evaluation engine or suites.

Review all expected values, coverage, metrics,
mutation discrimination, replay and thresholds.

Record the review in evaluation/reviews/.
Implementer self-review is not sufficient.

4. NEXT GOVERNANCE WORK:
Start P00-002, P00-003 and P01-001
after P00-001 closure.

P01-001 must contain concise user personas
with goals, tasks, permissions and usage context.

5. TECHNICAL FOLLOW-UPS:
P02-008: expected_version / atomic optimistic concurrency.
Respect P02-004 hard dependency.

P03-006: consume messages and apply their effects.
Respect P02-008 hard dependency.

6. QUALITY GATES:
Each PR must include critical self-review,
positive and negative tests, evidence and hashes.
Do not close any Work ID without its acceptance
criteria, hard dependencies and evidence.

Keep all changes in separate traceable PRs.
Do not weaken required CI checks.
Do not wait for the implementing agent's
self-review to count as independent review.
```

## Effect per item

| Item | Effect | Where |
|---|---|---|
| UAO-P00-001 | `DONE` / 100%, in a PR of its own and with no other status change. Checks:<br>• **Criterion** "an approved charter defining the vision, boundaries and non-guaranteed promises": `docs/02` §1–§6 (vision §2, the realistic promise §2, scope and what is out of scope §6), approved by A-1 and closed by this directive.<br>• **Hard dependencies:** none.<br>• **Evidence:** the two decision records, and the §1–§6 hash pinned in `roadmap/decisions/P00-001_CHARTER_APPROVAL.sha256` and checked by a test. | PR "UAO-P00-001 closure" |
| UAO-P11-009 | Stays `IN_PROGRESS`; scope expansion. | separate PR |
| Independent review of P11-009 | A reviewer who did not author the engine or the suites; recorded in `evaluation/reviews/`. | separate PR |
| UAO-P00-002, UAO-P00-003, UAO-P01-001 | Started after the P00-001 merge. P01-001 includes short personas. | separate PRs |
| UAO-P02-008 | `expected_version` / atomic equivalent. Its hard dependency UAO-P02-004 is `NOT_STARTED`, so the item cannot be closed until it is met. | separate PR |
| UAO-P03-006 | Message consumption that applies the effect. Its hard dependency is UAO-P02-008. | separate PR |

The A-1 limit still applies: approving §1–§6 does not approve every FR/NFR in §7 onward.
