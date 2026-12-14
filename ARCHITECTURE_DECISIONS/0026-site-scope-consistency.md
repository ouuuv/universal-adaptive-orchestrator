# ADR-0026: Consistent site scope on every workflow-derived and site-bound object

- Status: Accepted (2026-12-14)
- Extends: ADR-0025 (and ADR-0023)

## Context
A consistency audit of every control-plane and domain path after ADR-0025 found four paths that were
still only tenant-scoped for site-restricted principals:

| Path | Gap |
|---|---|
| `decide_approval` (`POST /v1/approvals/{id}/decide`) | Only `context_json.site` was checked. Approvals without a context site (step `requires_approval`, reconcile approvals) of a `plant2` workflow could be decided by a `plant1`-only approver. The list already hid them (ADR-0025), so the id worked as an unchecked reference. |
| Human tasks (`/v1/human-tasks`, `/{id}`, `accept/refuse/complete/reassign`) | List, get and actions ignored the workflow's site scope. |
| Dead letters (`GET /v1/dlq`) | Payloads of other sites' workflows were listed to restricted operators. |
| Nodes (`GET /v1/nodes`, `/{id}/history`, `drain/undrain/deregister`) | Nodes of every site were listed and could be drained by restricted operators. |

## Decision
- One implementation, `uao.security.site_scope`, used by the control plane and the human-task service:
  `labels()`, `workflow_visible()`, `workflow_clause()` (SQL), `site_visible()` (nodes).
- Workflow-derived objects (tasks, events, traces, commands, approvals, human tasks, dead letters, audit)
  are visible iff their workflow is visible (ADR-0025 rule: at least one recorded site, every recorded
  site a label). A node is visible iff its site is a label. `*` is never a label.
- Hidden objects answer **NotFound**, the same as a missing id (no existence oracle). This also applies
  to an approval of a hidden workflow that *has* a context site: the previous `Forbidden` for a
  foreign-site approver becomes `NotFound` (still a denial; the context-site check remains as a second
  layer for visible workflows).
- Unrestricted principals and admins are unaffected. The capability catalog (`/v1/capabilities`)
  is tenant metadata, not site-bound, and stays tenant-scoped; `mine()` of human tasks is bound to the
  caller's own Person and is unaffected.

## Migration and rollback
No schema change. Rolling back migration 3 (`uao_workflow_sites` renamed to
`uao_workflow_sites__retired_v3`) makes site-scoped reads of restricted principals fail with an error
(fail closed: never unfiltered data); unrestricted principals keep working. Re-applying migration 3
renames the table back and the previous scope is restored unchanged. Tested on SQLite and PostgreSQL.

## Consequences
- Tests: `tests/distributed/test_site_scope_consistency.py` (mixed tagged/untagged workflows, approvals
  without context site, human tasks, DLQ, nodes, rollback/roll-forward, the same over HTTP). Four of them
  fail on the code before this ADR.
- Evidence: `TEST_EVIDENCE/phase3/abac-site-scope-consistency/README.md`.
- Remaining (not in scope): time/context ABAC rules, IdP-sourced attributes (external blocker),
  `approval_ref` verification at the OT gateway (next item).
