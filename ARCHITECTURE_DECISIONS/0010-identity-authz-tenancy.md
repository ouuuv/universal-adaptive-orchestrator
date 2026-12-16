# ADR-0010: Identity, RBAC + ABAC and tenant isolation

- **Status:** accepted (2026-12-13). **Work IDs:** UAO-P08-001, UAO-P08-004, UAO-P08-101, UAO-P03-008.
- **Owner approval:** approved by the owner on 2026-12-16 (CR-0006 / D-1, decision A-2), with this explicit scope: RBAC/ABAC as the **target** identity design. The open gaps of UAO-P08-001 (expiry and renewal, OIDC) remain. Record: `roadmap/decisions/2026-12-16_CR-0006-D1_OWNER_DECISIONS.md`. Approval of the ADR does not close any work item.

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

## Implementation notes (Phase 1, 2026-12-13)
- Implemented roles in the distributed control plane (`uao.distributed.common.ROLES`):
  `admin`, `operator`, `submitter`, `approver`, `viewer`, `auditor`, `node`.
  A principal of tenant `*` is a platform principal. The richer role list
  above (`safety_officer`, `site_owner`, ...) and ABAC attributes arrive with
  the enterprise/OT model in Phase 2/3.
- Tokens are random 256-bit bearer tokens stored as SHA-256 hashes; bootstrap
  admin token written once to `UAO_BOOTSTRAP_TOKEN_FILE` (0600).
- Cross-tenant reads return 404; the requester of an approval cannot approve
  it; multi-approver approvals need distinct approvers and the exact `scope_hash`.
- The `UAO_AUTH_REQUIRED` switch for legacy `/api/*` routes is **not implemented yet**;
  the legacy single-process API is unchanged.
- Tests: `test_tenant_isolation_and_role_checks`, `test_two_person_approval_with_scope_binding`,
  `test_claim_matching_pool_site_labels_trust_and_tenant`.

## Implementation notes (2026-12-16, UAO-P08-101)
- **Principal kinds.** Admins can only create `user` and `service` principals. `node` principals come only
  from enrolment, and `attrs.node_id` / `attrs.cert_sha256` are platform-owned.
- **Node API checks.** The node API checks that the caller is the credential recorded on the node row.
- **Fixed escalation.** Before these changes, a tenant admin could mint a node credential for another
  tenant's node: Reproduced → Fixed → Regression-tested (`test_authz_escalation.py`).
- **Node workload identity.** Node tokens can be bound to an mTLS client certificate (ADR-0030).
