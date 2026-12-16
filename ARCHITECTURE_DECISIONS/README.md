# Architecture Decision Records

ADR-0001..0005 live in `docs/adr/` (original, kept unchanged). New ADRs live
here. An ADR is never deleted; superseded ADRs are marked `superseded by`.

| ADR | Title | Status | Work IDs |
|---|---|---|---|
| [0001](../docs/adr/0001-tech-stack.md) | Python + FastAPI + SQLite modular monolith | accepted, **amended by 0006** | UAO-P02-010 |
| [0002](../docs/adr/0002-persistence.md) | SQLite with WAL | accepted for local/legacy mode, **amended by 0006** | UAO-P03-005 |
| [0003](../docs/adr/0003-frontend.md) | Zero-build dashboard | accepted | UAO-P09-001 |
| [0004](../docs/adr/0004-execution-isolation.md) | Local execution isolation | accepted, **extended by 0013** | UAO-P08-005 |
| [0005](../docs/adr/0005-planner.md) | Deterministic planner | accepted, **extended by 0012** | UAO-P06-002 |
| [0006](0006-durable-state-store.md) | Durable state store: PostgreSQL (distributed), SQLite (single node) | accepted | UAO-P03-101 |
| [0007](0007-control-plane-coordination.md) | Partition leases + fencing tokens for control-plane authority | accepted | UAO-P06-101 |
| [0008](0008-messaging-outbox.md) | Transactional outbox/inbox + DB-backed dispatch queue | accepted | UAO-P06-104 |
| [0009](0009-worker-protocol.md) | Pull-based worker protocol with lease tokens and effect ledger | accepted | UAO-P06-102/103/105 |
| [0010](0010-identity-authz-tenancy.md) | Identity, RBAC+ABAC and tenant isolation | accepted | UAO-P08-101 |
| [0011](0011-ot-safety-boundary.md) | OT gateway safety boundary (read-only default) | accepted, **amended by 0019** | UAO-P04-101 |
| [0012](0012-hybrid-planner.md) | Hybrid planner with deterministic authorisation | accepted | UAO-P06-110 |
| [0013](0013-sandbox.md) | Quarantine/test sandbox with bubblewrap + rlimits | accepted | UAO-P08-103 |
| [0014](0014-observability-audit.md) | W3C trace context, OTLP export, hash-chained audit | accepted | UAO-P10-101, UAO-P08-104 |
| [0015](0015-compatibility-no-deletion.md) | Legacy engine retention and compatibility policy | accepted | UAO-P13-004 |
| [0016](0016-baseline-conflicts.md) | Conflicts between baseline package and mandate | accepted | UAO-P01-007 |
| [0017](0017-domain-model-knowledge-plane.md) | Enterprise/factory domain model and knowledge plane | accepted | UAO-P07-101, UAO-P07-102 |
| [0018](0018-human-tasks.md) | Human work items: responsibility, refusal, escalation, shifts | accepted | UAO-P06-109 |
| [0019](0019-ot-gateway-implementation.md) | OT gateway implementation (amends 0011) | accepted | UAO-P04-101, UAO-P04-102 |
| [0020](0020-enterprise-connectors.md) | REST routes in the HTTP connector; ERP simulator | accepted | UAO-P04-103, UAO-P11-103 |
| [0021](0021-sandbox-sbom.md) | bubblewrap sandbox for process connectors/importer; CycloneDX SBOM (amends 0013) | accepted | UAO-P08-005, UAO-P08-103, UAO-P08-003 |
| [0022](0022-audit-anchoring.md) | External HMAC anchoring of the audit hash chain | accepted | UAO-P08-104, UAO-P08-008 |
| [0023](0023-abac-extension.md) | ABAC: classification/clearance, read paths, site-scoped approvals | accepted | UAO-P08-101, UAO-P08-004 |
| [0024](0024-sqlite-stalled-writer-fencing.md) | Fencing of frozen SQLite writers (SQLite counterpart of PG session timeouts) | accepted | UAO-P06-101, UAO-P11-101 |
| [0025](0025-abac-workflow-site-scope.md) | ABAC site scope for workflows, tasks, approvals and audit listings | accepted | UAO-P08-101, UAO-P11-005 |
| [0026](0026-site-scope-consistency.md) | Consistent site scope: approval decisions, human tasks, DLQ, nodes | accepted | UAO-P08-101, UAO-P11-005 |
| [0027](0027-signed-approval-grants.md) | Signed approval grants verified independently by the OT gateway | accepted | UAO-P04-101, UAO-P08-101 |
| [0028](0028-access-context-time-rules.md) | Context and time rules on principals: validity, access windows, source networks | accepted | UAO-P08-101, UAO-P11-005 |
| [0029](0029-limits-quotas-budgets.md) | Limits, quotas and budgets per tenant/workflow/task/capability/node; loop bounds | accepted | UAO-P06-108, UAO-P06-103 |
| [0030](0030-node-workload-identity-mtls.md) | Node workload identity: mTLS certificate binding; node identities only from enrolment | accepted | UAO-P08-101, UAO-P06-103 |
| [0031](0031-admin-console.md) | Admin console on the distributed API; tenant list and usage routes | accepted | UAO-P09-101, UAO-P07-101 |
| [0032](0032-observability-scope-monitor-identity.md) | Observability scope: tenant-scoped metrics, platform-only cluster view, `monitor` identity | accepted | UAO-P08-004, UAO-P08-101 |
