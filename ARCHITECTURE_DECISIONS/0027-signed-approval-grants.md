# ADR-0027: Signed approval grants verified independently by the OT gateway

- Status: Accepted (2026-12-14)
- Amends: ADR-0019 (OT gateway), ADR-0011 (OT safety). Related: ADR-0010 (approvals).

## Context
The OT gateway refused advisory writes without an `approval_ref`, but it accepted **any non-empty
string**. Anyone holding the gateway write token (a compromised `ot-gateway` worker, a leaked token) could
invent an approval reference. The gateway could not check approvals itself: it has no access to the
control-plane database and should not need one, because OT stays inbound-only.

## Decision
- When the control plane dispatches a task, it re-checks that the task's approval is `APPROVED`, belongs
  to this task and belongs to this tenant. It then signs an **approval grant** with Ed25519
  (`uao.security.approval_grant`), carried in the dispatch payload as `approval_grant`.
- The grant's claims bind it to exactly one request: `approval_id`, `tenant_id`, `workflow_id`,
  `task_id`, `capability_id`, `operation`, `site`, `request_id` (the task's idempotency key), the
  **resolved** `input`, `iat`, `exp` and `kid`.
  - Token format: `uaoag1.<b64url canonical JSON>.<b64url signature>`.
  - The signature covers prefix and payload, and non-canonical payloads are rejected.
  - TTL is `UAO_APPROVAL_GRANT_TTL`, default 900 s. Every retry is re-signed.
- The signing key is the file named by `UAO_APPROVAL_SIGNING_KEY_FILE` (PKCS#8 PEM, mode 0600).
  - Create it with `uao approval-keygen --out FILE`, which never overwrites an existing file.
  - The coordinator refuses to start with a group/other-readable key.
  - Without a key, no grants are issued, so a grant-requiring executor refuses the effect (fail closed).
- The gateway in `advisory-write` mode **requires** `approval_public_keys: {kid: base64 public key}`.
  The config loader rejects a missing key, a malformed key or a kid that doesn't match its key.
  For each write the gateway checks, in this order (the deny code for each step is listed below):
  1. a grant is present;
  2. the key is known and the signature is valid;
  3. canonical form;
  4. `exp - iat <= approval_max_ttl_seconds` (default 3600), `iat` not in the future and not expired,
     each with `approval_clock_skew_seconds` tolerance (default 30);
  5. the binding: `operation == write_setpoint`, `request_id`, `input.tag`, `input.value`, and `site`
     (when the gateway has a `site`); an `approval_ref`, if sent, must equal the grant's approval;
  6. **one request per approval** (`APPROVAL_REUSED`).

  Deny codes, in the same order: `APPROVAL_REQUIRED`, `APPROVAL_INVALID`, `APPROVAL_EXPIRED`,
  `APPROVAL_MISMATCH`, `APPROVAL_REUSED`.
- Restart safety: on start the gateway rebuilds its applied requests and used approvals from its
  hash-chained audit log, so a replayed request or grant never reaches the plant twice. `write_status`
  also answers `applied: true` after a restart. The audit record stores the approval id and the grant's
  SHA-256, not the grant itself.
- The gateway holds only public keys, so a gateway compromise can't forge approvals for other executors.

## Consequences
- New runtime dependency: `cryptography>=46` (Ed25519). It is covered by the SBOM tool and Dependabot.
- Breaking for gateway configs: an `advisory-write` config now needs `approval_public_keys`; `read-only`
  configs are unchanged. Rollback is to revert the PR. There is no data migration; dispatch payloads only
  gain an optional field.
- Remaining:
  - The grant binds the **resolved** input. If a step's input is templated, the approver saw the
    template, not the resolved value. The gateway's own bounds, max step, rate limit and twin dry run
    still apply. Showing resolved values at approval time is a follow-up.
  - Key rotation is supported by multiple `kid`s, but no automated rotation exists.
  - HSM/KMS storage of the signing key is not implemented, because no real KMS is available here
    (external).
- Tests: `tests/distributed/test_approval_grants.py`, updated `test_ot_gateway.py` and `test_scenarios.py`.
- Evidence: `TEST_EVIDENCE/phase3/approval-grants/README.md`.
