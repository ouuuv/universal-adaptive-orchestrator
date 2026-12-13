# UAO Architecture (implementation notes)

This document maps the architecture package to the code. The package's own
documents are included verbatim in `docs/01_…` through `docs/05_…`; this file
explains how the implementation realises them.

## 1. Planes

```
[User / CLI / Dashboard]
          │
          ▼
   FastAPI (api.py)  ──►  UAO container (service.py)
          │
          ▼
  WorkflowEngine ── Planner ── Scheduler
          │            │
          │            └── CapabilityRegistry (lifecycle + health)
          ▼
  DelegationEngine ── PolicyEngine ── ValidationEngine
          │                 │
          │                 └── Approvals / Grants
          ▼
  ConnectorRegistry ── builtin | process | http | mcp | a2a | human
          │
          ▼
  ContextEngine ── MemoryResolver ── EventStore ── AuditLog ── SQLite
```

## 2. Request flow

1. `POST /api/goals` (or `uao goal run`) validates a `GoalRequest`.
2. `GoalInterpreter` normalises it; `Planner` produces a `Plan` (DAG).
3. `WorkflowEngine.submit` persists the workflow and one task per step, then
   transitions each task `DRAFT → PLANNED`.
4. `WorkflowEngine.run` loops:
   - `Scheduler.promotable` promotes tasks whose dependencies succeeded.
   - `Scheduler.select` applies priority and the concurrency limit.
   - `DelegationEngine.invoke` builds a context snapshot, checks policy,
     resolves the connector, invokes it, validates the output and stores an
     artifact plus an idempotency record.
   - Retryable failures schedule a backoff; permanent failures cancel dependents.
5. `_finalize` computes `SUCCEEDED`, `PARTIAL`, `FAILED` or `CANCELED`.

## 3. Trust and safety

- **Context layers** (UAO-DOC-03 §5.3) are built in `ContextEngine.build` with
  explicit trust labels. `PolicyEngine.assert_context_trust` rejects untrusted
  layers that try to set policy keys.
- **Hard deny rules** live in `PolicyEngine.check_invocation`: inactive or
  unhealthy capabilities are refused; critical capabilities need an explicit
  grant; manifests that inline secret values are blocked.
- **Approvals** are created for operations flagged `requires_approval`, for
  capabilities whose risk class is in `UAO_APPROVAL_RISK_CLASSES`, for manual
  autonomy, and for critical risk under autonomous autonomy.
- **Secrets** are referenced by environment-variable name (`auth_profile`), never
  stored in manifests or task records.

## 4. Persistence

One SQLite file (WAL) holds:

| Table | Purpose |
|---|---|
| `capabilities`, `capability_events` | registry + lifecycle history |
| `workflows`, `tasks`, `task_attempts` | orchestration state |
| `events` | append-only event history |
| `audit` | security/administrative trail |
| `approvals`, `grants` | human decisions and permissions |
| `artifacts` | validated outputs with digests |
| `context_snapshots` | frozen per-task context |
| `memory_facts` | project knowledge with provenance |
| `work_items` | roadmap registry |
| `idempotency` | cached invocation results |

## 5. Error taxonomy

`errors.py` mirrors UAO-DOC-04 §8. Retryable categories are `RATE_LIMITED`,
`TIMEOUT` and `TRANSIENT_UNAVAILABLE`; everything else fails fast or requires a
human decision.

## 6. Extending

- **New connector:** subclass `Connector`, implement `invoke` (and optionally
  `health`), register it in `connectors/__init__.py`.
- **New capability:** write a manifest, import it, run the health check, advance
  it to `ACTIVE`.
- **New planner strategy:** replace `Planner._heuristic_steps` or supply explicit
  steps; the DAG validation and execution loop stay unchanged.
