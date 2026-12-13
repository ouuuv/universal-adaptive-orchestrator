# ADR-0018: Human work items — responsibility, refusal, escalation, shifts

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P06-109.
- **Implements:** mandate A-7 (human tasks with responsibility, refusal, escalation and shifts).

## Decision
- A `kind: human` step whose `assignee` uses domain keys (`person`, `role`, `team`, `site`, `skills`) creates a
  human work item (`uao_human_tasks`); the legacy `{roles: [...]}` assignee keeps the Phase-1 approval behaviour.
- Candidates are resolved from the domain graph at creation time: role holders, team members, site scope,
  required skills, and — by default — only people currently **on shift** (`works_shift`, own or inherited from the
  team; overnight shifts supported). `forbid_requester` removes the workflow owner's person.
- States: `OFFERED → ACCEPTED → COMPLETED`, plus `UNASSIGNED` (nobody eligible now; re-checked every 30 s, e.g.
  when a shift starts) and `CANCELED` (workflow ended). Accept is exclusive (row lock + `row_version`).
- Refusal needs a reason (≥ 3 chars), is recorded and escalates immediately. Escalation chain per step:
  `{manager: true}` (the `reports_to` target of the refusing/current candidates) and/or `{role: …}`, triggered by
  refusal, by `escalate_after_seconds` without acceptance, or by `complete_within_seconds` overdue.
- Completion validates `output` against the step's JSON Schema, then a `human_completed` command lets the owning
  coordinator complete the task (fencing as for any other task). Output is available to later steps as
  `${step.output.output.<field>}`; `completed_by` is the `Person:key`.
- Operators can reassign with a reason. Every action is in the item's history and in the audit chain.

## Consequences
- People are resolved by the control plane, never by a model.
- Notifications (e-mail/chat) are **not implemented**; people poll `GET /v1/human-tasks/mine`, the CLI
  (`uao dist htask mine`) or the admin page.
- Calendars/holidays/time-zones beyond a per-shift `utc_offset_minutes` are not modelled.
