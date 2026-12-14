# ADR-0025: ABAC site scope for workflows, tasks, approvals and audit listings

- Status: Accepted (2026-12-14)
- Extends: ADR-0023 (closes its limitation "Workflow/task/audit listings are tenant-scoped but not site-filtered")

## Context
ADR-0023 enforced site scope on domain entities, OT routing and approval decisions. Workflows, their
tasks, events, traces, commands, the approval list and the audit list were only tenant-scoped, so a
principal restricted to `plant1` could list and read every workflow of its tenant, including other sites'.
Workflows had no site attribute: the only site information was each task's routing requirement.

## Decision
- Migration 3 (`workflow_site_scope`, non-destructive like all migrations) adds
  `uao_workflow_sites(workflow_id, tenant_id, site)`: one row per distinct site the workflow's steps
  resolve to **after** validation (gateway tag `site:X` for OT steps; for a human step routed to `*`,
  the assignee's site). `*` is recorded for site-less steps.
- A site-restricted principal (non-admin, `attrs.sites` without `*`) has a label set: its
  `attrs.sites` plus the keys of those Site entities. A workflow is visible to it iff it has at least one
  recorded site and **every** recorded site is in the label set (`*` never is, ADR-0023 rule 1).
- Enforced on `get_workflow` (tasks are returned there), `events`, `trace` (+ OTLP export), `command`
  and `list_workflows` (SQL `EXISTS`/`NOT EXISTS`, so `LIMIT` applies after the filter). Hidden workflows
  answer **404**, the same as a missing id.
- `list_approvals`: only approvals of visible workflows. `decide_approval` keeps the ADR-0023 site check.
- `/v1/audit`: a site-restricted auditor sees only rows with `resource_type=workflow` of visible
  workflows; all other rows (tenant, principal, capability, node, entity administration) are hidden.
- Submission: a site-restricted submitter may only submit steps that resolve to its sites (403 with
  `detail.sites`; nothing is written), so it can always see what it submitted.

## Consequences
- Fail closed: workflows created before migration 3 have no rows and are invisible to site-restricted
  principals until an admin resubmits them; unrestricted principals and admins are unaffected.
- A workflow mixing site-less steps with `plant1` steps is hidden from `plant1`-only principals.
- Audit rows of domain entities are not yet site-filtered individually (hidden for restricted auditors
  instead); `/v1/audit/verify` returns only chain status and stays available.
- Not implemented: time/context-based rules; per-task (rather than per-workflow) visibility.
