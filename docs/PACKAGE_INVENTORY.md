# Architecture package inventory

Source: `UAO_Architecture_Package_v0.1.0.zip` (272,650 bytes, extracted to
`/home/user/work/uao/UAO_Architecture_Package_v0.1.0`).

## Files

| Path | Size | Role |
|---|---|---|
| `MANIFEST.txt` | 4 KB | Lists the five core documents and supporting files; states the package is a documentation baseline, not an implemented system. |
| `README.md` | 4 KB | Arabic overview, reading order, governing rule (no work without a Work ID), meaning of 100% completion. |
| `REFERENCES.md` | 4 KB | Official references: MCP, A2A, OpenAPI, CloudEvents, OpenTelemetry, OCI Runtime, NIST SSDF, SLSA 1.2, SPIFFE, Temporal. |
| `ROADMAP.csv` | 32 KB | 119 work items across phases P00–P13, all `NOT_STARTED`, with acceptance criteria, dependencies, owners and priorities. |
| `docs/01_ROADMAP.md` | 16 KB | Roadmap and work registry rules, phases, gates, closure evidence. |
| `docs/02_PRODUCT_CHARTER_REQUIREMENTS.md` | 20 KB | Product definition, non-negotiable principles, FR-01…FR-12, NFRs, use cases. |
| `docs/03_REFERENCE_ARCHITECTURE.md` | 20 KB | Control/Execution/Data/Experience planes, core components, task model, data model, concurrency, recovery, ADR list. |
| `docs/04_UNIVERSAL_INTEGRATION_SPEC.md` | 20 KB | Capability types, channels, import/quarantine, manifest contract, connector SDK, response envelope, error taxonomy, lifecycle, versioning, MCP/A2A/OpenAPI. |
| `docs/05_GOVERNANCE_SECURITY_OPERATIONS.md` | 24 KB | Threat model, identity/authz, secrets, isolation, AI safety, testing layers, observability, reliability, cost, release, runbooks, SLOs. |
| `docx/01…05_*.docx` | 248 KB | Editable Word duplicates of the five Markdown documents (content parity verified). |
| `schemas/task-item.schema.json` | 4 KB | JSON Schema for a roadmap work item. |
| `schemas/capability-manifest.schema.json` | 4 KB | Draft JSON Schema for a capability manifest. |
| `templates/capability-manifest.example.yaml` | 4 KB | Illustrative manifest with no real connection or secrets. |

## Summary

The package defines **UAO — Universal Adaptive Orchestrator**: a single logical
coordination core that accepts goals, plans a DAG, discovers and selects
capabilities, delegates through connectors, validates outputs, records evidence
and recovers from failures. It is explicitly stack-neutral and documentation-only;
every technical choice is deferred to an ADR.

## What was implemented

All control-plane components, the connector SDK with six reference connectors,
the capability registry and lifecycle, the importer/quarantine pipeline, the
workflow engine, the HTTP API, the CLI, the dashboard, the work-registry
validator and the test suite. See `README.md` and `docs/ARCHITECTURE.md`.

## What was not implemented (and why)

- The DOCX duplicates are not copied into the repository; the Markdown sources
  are authoritative and included.
- Distributed scheduling, leader election and a message broker are deferred
  (UAO-DOC-03 §13 permits a modular monolith first).
- A production secrets manager and multi-tenant isolation are represented by
  interfaces and scoped queries, not by external infrastructure.
- Full A2A streaming/push notifications are out of scope; card discovery and
  `message/send` are implemented.
