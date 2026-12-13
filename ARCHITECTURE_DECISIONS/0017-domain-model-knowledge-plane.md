# ADR-0017: Enterprise/factory domain model and knowledge plane

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P07-101, UAO-P07-102.
- **Implements:** mandate A-6 (data/knowledge plane with provenance), A-7 (entity model and cross-process dependencies).

## Context
The baseline package does not model organisations, plants or people (ADR-0016 #3). Mandate A-7 lists 36 entity
types (Org … Delivery) and requires dependencies across processes; A-6 requires that every fact carries
provenance, version, owner, date, scope and trust.

## Decision
- One generic, typed graph in the same durable store as the runtime (migration 2, `uao_entities`,
  `uao_entity_versions`, `uao_relations`, `uao_facts`). The code-defined schema (`uao.domain.model`) gives every
  type a category, allowed parents, typed attributes, required attributes and, for operational objects, a state
  machine (WorkOrder, Machine, Alarm, Incident, MaintenanceRequest, QualityCase, Delivery). `GET /v1/domain/schema`
  publishes it.
- Entities are addressed as `ent_…` or `Type:key` (unique per tenant). Every write bumps `version`, stores a full
  snapshot in `uao_entity_versions` and an audit-chain record. Optimistic concurrency via `if_version`. State only
  changes through `transition` (validated against the state machine). Entities are archived, never deleted.
- Relations are typed (`member_of`, `holds_role`, `reports_to`, `works_shift`, `depends_on`, `uses`, `fulfills`,
  …) with allowed source/target types; `depends_on` and `reports_to` are kept acyclic. `impact` follows hierarchy
  and dependency edges to answer "what is affected if X stops".
- Facts: `(subject, predicate, value)` + `source`, `source_version`, `owner`, `observed_at`, `valid_from/to`,
  `scope`, `trust` (`untrusted < external < internal < verified`). A newer fact supersedes the current one only if
  it is at least as trusted; otherwise it is kept as history (`history_late`, `history_lower_trust`). Only
  `admin`/`steward` may assert `verified`. `as_of` queries return the fact valid at a time.
- Workflow steps of `kind: domain` (`upsert_entity`, `transition`, `link`, `record_fact`, `adjust_inventory`,
  `check_budget`, `spend_budget`, `get_entity`, `impact`) run inside the coordinator's fenced transaction under a
  savepoint: a failing step rolls back its partial writes and fails with `DOMAIN_<code>`.
- Access: tenant isolation everywhere; writes need `admin|operator|steward`; principals with `attrs.sites`
  (ABAC) can only write entities under those sites and cannot submit domain steps.
- Bundles (`uao-domain-v1`) export/import a tenant's graph all-or-nothing.

## Consequences
- Simple and transactional with the workflow state; no second database to keep consistent.
- Not a graph database: `impact` is bounded (`depth`, default 6) and computed on request. Large graphs
  (>10^5 entities) were **not measured**.
- Schema changes are code changes (reviewed), not runtime configuration.
