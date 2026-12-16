# ADR-0029: Limits, quotas and budgets per tenant, workflow, task, capability and node

- Status: Accepted (2026-12-16)
- Work ID: UAO-P06-108. Related: UAO-P06-103 (node runtime), ADR-0008 (back-pressure), ADR-0013/0021 (sandbox).

## Context
UAO-P06-108 asks for quotas, budgets and resource limits at five levels: tenant, workflow, task, capability
and node. Its acceptance criterion is "work above a limit is rejected, and a test proves unbounded loops
are prevented".

Before this decision:
- Some limits existed: tenant `max_active_workflows` and `max_inflight_tasks`, a workflow `budget.max_cost`,
  deadlines, `max_attempts` clamped to 20, the 500-step cap and node slots.
- Numeric inputs were not validated:
  - `timeout_seconds` was unbounded.
  - A negative `resources.cost` refunded the budget.
  - `"3"` and `true` were coerced with `int()`.
  - A malformed stored budget raised inside every coordinator tick.
- Node CPU/RAM was not considered at all.
- Two retry loops had no bound, found while writing the loop tests (see below).
- Concurrent submits on PostgreSQL could exceed `max_active_workflows` (see below).

## Decision

### Where limits live
- `uao.distributed.limits` holds the platform caps and the validators.
- Submit-time violations raise one of two errors:
  - `LimitExceeded` (HTTP 422, `LIMIT_EXCEEDED`): permanent. Retrying the same request will not help.
  - `Overloaded` (HTTP 429): capacity that frees up later.
- Malformed values of the wrong type raise `DistError` (400).

### Limits by level

| Level | Limit | Enforced at | Over the limit |
|---|---|---|---|
| Tenant | `max_active_workflows` | submit, tenant lock (PG) | 429 |
| Tenant | `max_active_cost`: sum of `budget.max_cost` of RUNNING/COMPENSATING workflows | submit, tenant lock (PG) | 429; 422 if the workflow has no cap |
| Tenant | `max_steps_per_workflow` | submit | 422 |
| Tenant | `max_cost_per_workflow`: inherited as `budget.max_cost` when absent | submit | 422 when asked for more |
| Tenant | `max_inflight_tasks` | coordinator admission, tenant lock (PG) | held back |
| Workflow | `max_inflight_tasks_per_workflow` | coordinator admission | held back |
| Workflow | `budget.max_cost` `[0, 1e12]`; `deadline_seconds` `(0, 30 d]` | submit and runtime | 422 / `BUDGET_EXCEEDED` / `DEADLINE_EXCEEDED` |
| Workflow | at most 500 steps; acyclic DAG; known dependencies | submit | 422 / 400 |
| Task | `max_attempts` integer `[1, 20]` (was clamped, now rejected) | submit | 422 |
| Task | `timeout_seconds` integer `[1, 86400]`; `deadline_seconds` `(0, 30 d]` | submit | 422 |
| Task | `resources.cost` `[0, 1e12]`; `resources.cpu` `[0, 1024]`; `resources.memory_mb` integer `[0, 16 TiB]` | submit | 422 |
| Capability | `max_inflight_tasks_per_capability`; circuit breaker | coordinator admission | held back |
| Node | `slots`; CPU/RAM reservation | claim (node row locked) | stays QUEUED |

### Node CPU/RAM
- A step's declared `resources.cpu` / `resources.memory_mb` is copied into the dispatch requirements.
- A node claims a dispatch only when its demand fits the node's declared capacity minus the demand of the
  leases it already holds.
- A dimension the node does not declare does not fit (fail closed).
- Workers report `cpu` and `memory_mb` from the host. `UAO_NODE_CPU` / `UAO_NODE_MEMORY_MB` lower them;
  `cpus` is kept for older control planes.
- At claim time these are **scheduling reservations**. A leased dispatch carries its reservation
  (`resources`) to the worker, which passes it to the connector in `InvocationContext.metadata["resources"]`.
- **Memory is also an OS limit** for sandboxed process connectors (UAO-P06-103):
  - The address-space rlimit is the smaller of the manifest `resource_limits.memory_mb` (default 512) and the
    task's declared `memory_mb`, with a 64 MB floor.
  - A declaration can lower the manifest ceiling but never raise it.
  - Malformed declarations are ignored.
- **CPU is not enforced as a share of cores.** The sandbox only caps CPU seconds (`resource_limits.cpu_seconds`).
  cgroup CPU quotas are not implemented. In-process builtin and HTTP connectors have no OS limit beyond the
  worker process itself.
- Steps without a declared demand use slots only, as before.

### Fail-closed reads
These values were written before validation existed, so they are re-checked when read:
- **Stored quotas** (`control.stored_quotas`): a malformed value is enforced as 0.
- **Stored budget and cost** (`coordinator._budget_numbers`):
  - A malformed cap is treated as 0.
  - A malformed or negative cost blocks a capped workflow.
  - The task fails with `BUDGET_EXCEEDED`; the tick does not crash.
- **Active-cost accounting:** an active workflow with no valid cap counts as the platform maximum.

### Concurrency
Tenant-wide checks that count rows and then insert take a transaction-scoped PostgreSQL advisory lock per
tenant, then count after the lock:

| Lock key | Taken in |
|---|---|
| `uao.tenant_submit:<tenant>` | submit (`max_active_workflows`, `max_active_cost`) |
| `uao.tenant_inflight:<tenant>` | coordinator (`max_inflight_tasks`) |

- The lock is only taken when the matching quota is set.
- The per-capability lock uses the two-int key space, so the three never alias.
- Workflow-level counts need no lock: one workflow belongs to one fenced partition owner.
- Quotas are read before the lock, so a concurrent quota change may apply one request or tick late.

### Unbounded loops
Every path that dispatches a task again is bounded:

| Path | Bound |
|---|---|
| Retries | `max_attempts` ≤ 20 |
| Lease loss, idempotent task | `max_attempts + LEASE_LOSS_BUDGET` (5), then `TOO_MANY_LEASE_LOSSES` |
| Lease loss, non-idempotent task whose effect never began | same budget, then `TOO_MANY_LEASE_LOSSES` (**was unbounded**) |
| Lease loss of a reconcile dispatch | same budget, then human reconciliation; never failed, the effect is UNKNOWN (**was unbounded**) |
| Compensation | runs once per failed workflow; a compensation failure does not compensate again |
| DAG | acyclic, at most 500 steps; the planner is capped by `max_steps` |

## Consequences
- **Behaviour changes:**
  - `max_attempts` above 20 and `timeout_seconds` above one day are rejected instead of clamped or accepted.
  - Legacy string quotas block until rewritten.
  - A tenant that sets `max_active_cost` needs every workflow to carry a cap, either directly or through
    `max_cost_per_workflow`.
- `LimitExceeded` is a new 422 error code for API clients.

## Not covered
- No time-windowed spend budgets (per day or month).
- No per-pool queue depth limits (ADR-0008).
- No cgroup CPU-share enforcement; memory is OS-enforced only for sandboxed process connectors.
- No test of a quota update concurrent with admission.

## Tests
- `tests/distributed/test_limits.py`
- `tests/distributed/test_core_inproc.py`: quota, race and lease tests.
- `tests/security/test_sandbox.py::test_declared_task_memory_reservation_is_an_os_limit_in_the_sandbox`
- Evidence: `TEST_EVIDENCE/p06-108/limits-budgets-node-resources.md`.
