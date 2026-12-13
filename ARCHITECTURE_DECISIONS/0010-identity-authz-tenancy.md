# ADR-0010: Identity, RBAC + ABAC and tenant isolation

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P08-001, UAO-P08-004, UAO-P08-101, UAO-P03-008.

## Decision
- Principals: users/services (`uao_principals`, API keys stored as SHA-256
  hashes with a per-key salt) and nodes (ADR-0009). Bearer token in
  `Authorization`. OIDC is a documented integration point (untested).
- RBAC: roles `platform_owner`, `tenant_admin`, `operator`, `approver`,
  `safety_officer`, `site_owner`, `requester`, `viewer`, `auditor`, `node`.
  Each route declares the permission it needs.
- ABAC: tenant, site and data-classification attributes are evaluated by a
  deterministic policy function; every query on tenant data is scoped by the
  caller's tenant. A principal of tenant A receives 404 for tenant B objects.
- Separation of duties: the requester of an approval cannot approve it.
- Secrets: referenced by name through a `SecretProvider` (env or file vault);
  values never stored in manifests, configuration, logs or audit; redaction is
  applied to logs, errors and events.
- Legacy routes (`/api/*`) stay available for compatibility; when
  `UAO_AUTH_REQUIRED=1` they also require a token (default for the distributed
  control plane).
