# ADR-0012: Hybrid planner with deterministic authorisation

- **Status:** accepted (2026-12-13). Extends ADR-0005. **Work IDs:** UAO-P06-002, UAO-P06-110, UAO-P05-006.

## Decision
Planning sources, in order: explicit steps → process templates (rules for
enterprise/factory processes) → optional model proposal (any model provider
connector). Model output is **untrusted data**: it is parsed into a candidate
DAG and must pass the same validation as any plan (known capabilities,
schemas, DAG acyclicity, depth/size/budget limits, policy). Capability
selection = hard filters (lifecycle ACTIVE, health, trust, licence allowlist,
permissions, site/data residency, pool availability, schema compatibility)
then a transparent weighted score (measured quality, cost, latency,
availability, failure history) — every candidate's filter outcome and score
components are recorded in `plan.selection_log`. Approval points are inserted
deterministically from risk class and policy. The model never authorises.
