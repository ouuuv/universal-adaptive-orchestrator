# UAO-P08-101: privilege escalation (forged node identity) and mTLS node workload identity

- Date: 2026-12-16
- Branch: `feat/p06-103-complete`, stacked on `feat/p06-108-complete` (PR #25)
- Design: `ARCHITECTURE_DECISIONS/0030-node-workload-identity-mtls.md`
- Scope: **local results**. CI results are reported separately in the pull request.
- Counts for the full suites are in `raw/RESULTS.md`.

## Finding: tenant admin can impersonate another tenant's node
Status: Statically identified → Reproduced → Fixed → Regression-tested (local).

### Reproduction
Script `raw/forge.py`, output `raw/repro-p08-101-forged-node.log`:
```
forged principal tenant: beta kind: node
claimed: [('acme', True, ['text'])]
lease token received: True
acme task output after forged report: [{'text': 'FORGED BY BETA'}]
```

### Steps
1. Tenant `beta` admin calls `create_principal(kind="node", attrs={"node_id": <acme node>})`. This was
   accepted.
2. The forged token claims `acme`'s queued task. The task input is disclosed.
3. The forged token reports a result. The coordinator applies it to `acme`'s workflow (integrity).

### Root cause
- `create_principal` accepted any `kind` and any `attrs`.
- `_node_for` trusted `kind == "node"` and `attrs.node_id` without checking `uao_nodes.principal_id`.

### Fix
- `create_principal` only accepts `kind ∈ {user, service}`.
- `node_id` and `cert_sha256` are reserved attributes.
- `_node_for` requires `node.principal_id == caller` and the same tenant.

After the fix, the same script is refused at step 1 (`raw/after-fix-p08-101-forged-node.log`).

### Regression tests
`tests/distributed/test_authz_escalation.py`.

With the three checks removed, 9 of 12 SQLite cases fail (`raw/repro-p08-101-escalation-tests-prefix.log`).
That includes the "pre-existing forged principal" cases, which shows that `_node_for` alone also protects
against principals created before the fix.

### Other escalation probes
Script `raw/probe.py`, output `raw/probe-p08-101-escalation.log`.

Refused as expected:
- an operator creating principals or setting quotas;
- a tenant admin acting on another tenant (quotas, enrolment tokens, node drain, revoking the platform admin);
- a node token submitting workflows or creating principals.

Allowed, and not an escalation:
- A site-scoped or clearance-limited **admin** creating broader principals. Admins of a tenant bypass site and
  clearance checks by design (ADR-0023), so an admin's own `sites`/`clearance` attributes carry no authority.
  This is recorded as a design property, not a defect.
- A tenant admin issuing `trust=high` enrolment tokens for their own tenant. Such nodes can only claim that
  tenant's work.

## mTLS workload identity
`tests/distributed/test_mtls_workload_identity.py` uses real TLS against a real `uao server` process. The PKI
is generated per test: a node CA, two node certificates, and a foreign CA.

| Case | Result |
|---|---|
| token + enrolment cert | 200 |
| token + other CA-signed cert | 403 `client_certificate_mismatch` |
| token without cert | 403 `client_certificate_required` |
| foreign-CA cert | TLS refused, no HTTP response |
| re-registration with another cert | 403; the binding is not moved |
| `UAO_NODE_REQUIRE_CLIENT_CERT=1` | enrolment without a certificate returns 401 |
| legacy unbound node | bound on its first mTLS re-registration (`node.certificate_bound` audited) |
| `uao worker --client-cert` process | enrolls and completes a workflow over mTLS |

Audit:
- `node.register` carries `cert_sha256`.
- The denials are audited as `auth.context_denied`.
- `/v1/audit/verify` returns ok.

Mutation check: with the binding check in `authenticate` disabled, 2 tests fail
(`raw/mutation-p08-101-binding.log`).

### Defect found by the tests (test PKI, not product)
- The first full py3.14 run had 5 failures (`raw/first-run/full-py3.14.log`): `Missing Authority Key
  Identifier`.
- Cause: Python 3.13+ verifies with `VERIFY_X509_STRICT`, and the test certificates lacked the RFC 5280 key
  identifiers.
- Fix: the test PKI now adds the AKI/SKI extensions. ADR-0030 documents the certificate requirement.

## Known gaps
- No CRL/OCSP.
- No automatic certificate rotation.
- A TLS-terminating proxy in front of the control plane hides the client certificate; this is not supported.
- The baseline rows UAO-P08-001 and UAO-P08-004, which P08-101 depends on, are still NOT_STARTED in the roadmap.
