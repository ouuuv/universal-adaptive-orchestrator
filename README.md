# Universal Adaptive Orchestrator (UAO)

A capability-centric coordination platform: one logical orchestration core that
plans goals, selects capabilities, delegates work through connectors, validates
results, records evidence and recovers from failures.

This repository is a working implementation of the architecture package
`UAO_Architecture_Package_v0.1.0` (five documents: roadmap, product charter,
reference architecture, universal integration spec, governance/security/ops).
The package itself was documentation-only; this project turns it into runnable
software.

- **Backend:** Python 3.11+ / FastAPI / SQLite
- **Frontend:** zero-build dashboard served by the backend
- **CLI:** `uao` command with capability, goal, workflow, approval and roadmap commands
- **Tests:** 72 unit + integration tests (pytest)

---

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# create the database, load the roadmap and activate built-in capabilities
python3 -m uao.cli seed

# run the API + dashboard
python3 -m uao.cli serve --port 8000
# open http://127.0.0.1:8000
```

Run a goal from the CLI:

```bash
python3 -m uao.cli goal run --file examples/goals/normalize-and-count.json
```

Run the tests:

```bash
PYTHONPATH=src python3 -m pytest
```

> The package is importable from `src/`. Either install it with
> `pip install -e .` or prefix commands with `PYTHONPATH=src`.

---

## What it does

1. **Goal intake** — accepts a natural-language goal or an explicit plan.
2. **Planning** — builds a validated DAG of tasks (cycle detection, depth limit).
3. **Capability selection** — consults the registry; only `ACTIVE` capabilities
   with acceptable health and permissions are invoked.
4. **Delegation** — translates a task into a connector call with an idempotency
   key and a minimal, trust-ordered context snapshot.
5. **Validation** — checks structured output against the declared JSON Schema
   and assigns a trust label (`unverified` → `validated` → `approved`/`rejected`).
6. **Approvals** — high/critical risk operations pause for a scoped human decision.
7. **Recovery** — retryable errors back off and retry; permanent failures cancel
   dependents and mark the workflow `PARTIAL`/`FAILED`.
8. **Evidence** — every transition, invocation, artifact and decision is recorded
   in the event history and the audit trail.

---

## Architecture overview

The implementation follows the four planes from `docs/03_REFERENCE_ARCHITECTURE.md`.

| Plane | Package section | Implementation |
|---|---|---|
| Control | §2, §4 | `workflow.py`, `planner.py`, `scheduler.py`, `delegation.py`, `policy.py`, `registry.py` |
| Execution | §2, §12 | `connectors/` (builtin, process, HTTP, MCP, A2A, human) |
| Data & Knowledge | §2, §7, §9 | `db.py`, `events.py`, `context.py`, `memory.py`, `audit.py` |
| Experience | §2 | `api.py` + `web/` dashboard + `cli.py` |

### Core components → code

| Component (UAO-DOC-03 §4) | Module |
|---|---|
| Goal Interpreter | `planner.GoalInterpreter` |
| Planner | `planner.Planner` |
| Scheduler & Resource Manager | `scheduler.Scheduler` |
| Delegation Engine | `delegation.DelegationEngine` |
| Validation Engine | `validation.ValidationEngine` |
| Policy & Approval Engine | `policy.PolicyEngine` |
| Context Engine | `context.ContextEngine` |
| Capability Registry | `registry.CapabilityRegistry` |
| Workflow State & Event History | `workflow.WorkflowEngine`, `events.EventStore` |
| Memory & Knowledge Resolver | `memory.MemoryResolver` |
| Observability & Audit | `observability.py`, `audit.AuditLog` |
| Importer / quarantine | `importer.Importer` |
| Work registry | `roadmap.RoadmapRegistry` |

### Task lifecycle

```
DRAFT → PLANNED → READY → RUNNING → SUCCEEDED
                     ↑         ├──→ WAITING_APPROVAL → READY
                     │         ├──→ RETRY_SCHEDULED → READY
                     │         └──→ FAILED
                     └── WAITING_DEPENDENCY
```

Illegal transitions raise `InvalidTransition`; terminal states are never
rewritten. Retries create new attempts on the same task with an idempotency key.

### Capability lifecycle

```
DISCOVERED → QUARANTINED → INSPECTED → TESTED → APPROVED → ACTIVE
                                                        ↘ DISABLED / DEPRECATED / REVOKED → ARCHIVED
```

Activation gates: owner, source digest/provenance, assessed risk class, at least
one operation, and a health check that is not `unhealthy`.

---

## Capability manifest

Capabilities are described by the manifest contract from
`docs/04_UNIVERSAL_INTEGRATION_SPEC.md` §5. See
`examples/capabilities/` for process, MCP, HTTP and human examples.

```yaml
manifest_version: "1.0"
capability_id: "org.example.process-echo"
name: "Process Echo"
description: "Echoes the input payload through a local JSON-stdio process."
kind: "tool"
version: "1.0.0"
publisher: "UAO Examples"
source: { type: "file", digest: "sha256:example" }
protocol: "process-json-stdio"
entrypoint: { command: ["python3", "examples/tools/echo_tool.py"] }
operations:
  - name: "echo"
    input_schema: { type: "object" }
    output_schema: { type: "object" }
    idempotent: true
    timeout_seconds: 10
permissions: { network: "deny", secrets: [] }
resource_limits: { memory_mb: 128 }
risk_class: "low"
owner: "team-integrations"
provenance: { source_digest: "sha256:example" }
```

Import it (lands in `QUARANTINED`), then advance it through the lifecycle:

```bash
python3 -m uao.cli capability import examples/capabilities/process-echo.yaml --activate
```

### Supported protocols

| Protocol | Connector | Notes |
|---|---|---|
| `builtin` | `BuiltinConnector` | Deterministic reference tools |
| `process-json-stdio` | `ProcessConnector` | JSON on stdin/stdout, timeout, minimal env |
| `http` / `rest` | `HttpConnector` | JSON envelope, auth via env-var reference |
| `mcp` | `McpConnector` | MCP handshake + `tools/call` over stdio |
| `a2a` | `A2AConnector` | Agent Card discovery + `message/send` |
| `human` | `HumanConnector` | Creates an approval and pauses the task |

---

## HTTP API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness and counts |
| GET | `/metrics` | Counters and gauges |
| GET | `/api/capabilities` | List capabilities |
| POST | `/api/capabilities/import` | Import a manifest or path |
| POST | `/api/capabilities/{id}/advance` | Advance one lifecycle step |
| POST | `/api/capabilities/{id}/transition` | Explicit lifecycle transition |
| POST | `/api/capabilities/{id}/health` | Run the health check |
| POST | `/api/goals?run=true` | Submit (and optionally run) a goal |
| GET | `/api/workflows` | List workflows |
| GET | `/api/workflows/{id}` | Workflow + tasks |
| POST | `/api/workflows/{id}/run` | Run/resume a workflow |
| POST | `/api/workflows/{id}/cancel` | Cancel a workflow |
| GET | `/api/approvals` | List approvals |
| POST | `/api/approvals/{id}/decide` | Approve or reject |
| GET | `/api/events` | Event history |
| GET | `/api/audit` | Audit trail |
| GET | `/api/roadmap` | Work registry |
| GET | `/api/roadmap/stats` | Registry stats + validation problems |
| GET | `/api/memory` | Search project memory |
| GET/POST | `/api/grants` | List/create grants |

Interactive docs are available at `/docs` (FastAPI/OpenAPI).

---

## Project layout

```
src/uao/
  config.py          settings from environment
  errors.py          error taxonomy (UAO-DOC-04 §8)
  models.py          domain models + state machines
  db.py              SQLite schema and access
  events.py          append-only event history
  audit.py           audit trail
  observability.py   tracing, metrics, redaction
  registry.py        capability registry + lifecycle gates
  importer.py        import, fingerprint, quarantine, inspect
  context.py         layered context snapshots
  memory.py          project memory with provenance
  policy.py          approvals, grants, hard deny rules
  validation.py      JSON Schema validation + trust labels
  planner.py         goal interpreter + DAG planner
  scheduler.py       dependency/priority/concurrency selection
  delegation.py      capability invocation + idempotency + artifacts
  workflow.py        orchestration loop and task state machine
  roadmap.py         work registry (CSV) + validation
  seed.py            built-in capability catalogue
  service.py         application container
  api.py             FastAPI app
  cli.py             command-line interface
  connectors/        connector SDK + reference connectors
  web/               dashboard (HTML/CSS/JS)
tests/               72 unit and integration tests
examples/            manifests, goals, reference tools
schemas/             capability + work-item JSON Schemas
roadmap/ROADMAP.csv  the package's work registry
docs/                architecture docs, ADRs, package inventory
```

---

## Design decisions (defaults chosen where the package was silent)

The package deliberately leaves the stack open and requires ADRs. The choices
made here are recorded in `docs/adr/`:

- **ADR-0001 — Python + FastAPI + SQLite.** Mainstream, zero external services,
  runs on a laptop and in CI. The core is a modular monolith (UAO-DOC-03 §13).
- **ADR-0002 — SQLite with WAL.** Durable state, events, audit and idempotency in
  one file; swap for PostgreSQL behind the same repository boundary later.
- **ADR-0003 — Zero-build dashboard.** Vanilla ES modules served by FastAPI, so
  the project runs with one command and no Node toolchain.
- **ADR-0004 — Execution isolation.** Local processes get a scratch cwd, minimal
  environment and a hard timeout; untrusted code is never run in-process.
- **ADR-0005 — Deterministic planner.** Explicit plans are the primary path; the
  keyword heuristic is documented and never invents unregistered capabilities.

---

## Distributed runtime (Phase 1)

Beside the original single-process engine (kept unchanged, `uao serve`), the
repository contains a distributed runtime under `src/uao/distributed/`:
multiple control-plane replicas coordinate through partition leases with
fencing epochs on a shared store (PostgreSQL; SQLite for single-host use),
and worker nodes run as separate processes that enroll, pull work with leases,
heartbeat, checkpoint and record side effects in an effect ledger.

```bash
pip install -e '.[postgres]'
export UAO_BOOTSTRAP_TOKEN_FILE=$PWD/admin.tok
uao server --store sqlite:///$PWD/uao.db --port 8080 --replica-id r0 &
uao dist --server http://127.0.0.1:8080 --token-file admin.tok tenant acme --name Acme
uao dist --server http://127.0.0.1:8080 --token-file admin.tok enroll --out enroll.tok
uao worker --server http://127.0.0.1:8080 --enrollment-token-file enroll.tok \
  --credential-file node.cred.json --spool node.spool.db &
```

Delivery is at-least-once; there is no exactly-once claim. Design: ADR-0006..0010
in `ARCHITECTURE_DECISIONS/`; operations: `OPERATIONS_RUNBOOKS/`; status and
untested gates: `EXECUTION_STATUS.md`. Tests: `tests/distributed/` (set
`UAO_TEST_PG_URL` to also run every test on PostgreSQL).

## Enterprise, factory and OT (Phase 2)

- Domain model and knowledge plane (`src/uao/domain/`, ADR-0017): versioned
  enterprise/factory entities, typed links, facts with source/owner/time/scope/
  trust, atomic export/import (`uao dist entity|link|fact|domain-export|domain-import`).
- Human work items (ADR-0018): shift-based assignment, exclusive accept,
  refusal, timeout escalation, separation of duties (`uao dist htask ...`).
- OT gateway (`uao ot-gateway --config gw.json`, ADR-0019 amending ADR-0011): a
  separate process, read-only by default, tag allowlist, value/rate bounds,
  digital-twin dry run, no run/stop/bypass/E-stop commands, two-role approval
  (`site_owner` + `safety_officer`) for setpoint writes. The backend is a plant
  simulator (`src/uao/ot/plant.py`) whose interlocks are independent of UAO.
  Real PLC / OPC UA / MQTT drivers are not implemented.
- ERP simulator (`uao erp-sim`, test/demo only) and REST routes in the HTTP
  connector (ADR-0020).

Scenarios: `tests/distributed/test_scenarios.py`. Runbooks:
`OPERATIONS_RUNBOOKS/domain-model.md`, `human-tasks.md`, `ot-gateway.md`.

## Testing

```bash
PYTHONPATH=src python3 -m pytest -q
```

Coverage includes: manifest validation, lifecycle gates, planner DAG/cycles,
schema validation, policy/approvals/grants, retry and partial failure, approval
pause/resume, idempotency, importer inspection, all connectors (including a real
local HTTP server and a real MCP stdio server), the HTTP API and an end-to-end
import → activate → run → evidence flow.

---

## Known findings in the source package

The shipped `roadmap/ROADMAP.csv` contains **three dependency cycles**
(`UAO-P04-002 ↔ UAO-P08-005`, a longer P04/P08 cycle, and
`UAO-P07-006 ↔ UAO-P11-009`). The work-registry validator reports them instead
of hiding them; see `docs/ROADMAP_FINDINGS.md`. This is a defect in the source
package, not in the implementation.

---

## Deliberately out of scope

- Multi-tenant isolation beyond a `tenant_id` column and scoped queries.
- A production secrets manager (the code resolves credentials by environment
  variable name; no secret is ever stored in a manifest).
- Distributed scheduling / leader election (the package allows a modular
  monolith first; see UAO-DOC-03 §13).
- A full A2A task-lifecycle client (card discovery + `message/send` are
  implemented; streaming and push notifications are not).
- The package's DOCX duplicates of the five Markdown documents are not copied
  into the repo; the Markdown sources are authoritative and included in `docs/`.

---

## License

Apache-2.0. See `LICENSE`.
