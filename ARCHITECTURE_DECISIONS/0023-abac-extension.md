# ADR-0023: ABAC — data classification, clearance, read-path enforcement and site-scoped approvals

- **Status:** accepted (2026-12-13). Extends ADR-0010, ADR-0017. **Work IDs:** UAO-P08-101, UAO-P08-004.

## Decision
- Labels `public < internal < confidential < restricted` in `entity.attrs.classification` (default `internal`;
  unknown labels are treated as `restricted`). Principals carry `attrs.clearance` (default `internal`) and
  optional `attrs.sites` (list of Site entity ids or `"*"`); both are validated at `create_principal`.
- `uao.security.abac.explain(principal, site_id, classification)` is the single deterministic decision function;
  administrators bypass it.
- Writes (upsert, transition, archive, link, record_fact) raise `Forbidden` if the actor may not see the old or new
  label/site; writing a label above one's clearance is forbidden; invalid labels raise a validation error.
- Reads (get, history, list, facts, impact) return **NotFound** for invisible objects so they are not an existence
  oracle; children and relations are filtered; impact analysis returns `hidden_by_policy` (count only).
- Export is forbidden for site-restricted principals and for principals whose clearance is below the most
  sensitive label present in the tenant.
- OT steps on a gateway capability tagged `site:X` are routed with `requirements.site = X` (conflicting explicit site
  → validation error). The approval context carries the site; `decide_approval` requires an approver whose
  `attrs.sites` include that site (by Site entity id or key) or is unrestricted.

## Consequences
- Tested on SQLite and PostgreSQL in `tests/distributed/test_abac.py`.
- Attribute-based rules beyond site/classification (time of day, device posture, purpose) are not implemented.
  Workflow/task/audit listings are tenant-scoped (ADR-0010) but not site-filtered.
  (Addressed by ADR-0025, 2026-12-14.)
