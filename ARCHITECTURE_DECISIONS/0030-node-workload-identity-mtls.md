# ADR-0030: Node workload identity via mTLS certificate binding; node identities only from enrolment

- Status: Accepted (2026-12-16)
- Work ID: UAO-P08-101. Extends: ADR-0009 (worker protocol), ADR-0010 (identity), ADR-0028 (context rules).

## Context
UAO-P08-101 listed two open items:
- No node workload identity beyond bearer tokens. A copied node token worked from anywhere.
- No site filter on workflow and task listings. This was closed earlier by ADR-0025.

While writing the negative escalation tests for this item, a privilege escalation was found. It was
**Reproduced**: see `TEST_EVIDENCE/p08-101/`.
1. `create_principal` accepted any `kind` and any `attrs`.
2. A tenant admin could therefore create `kind="node"`, `attrs.node_id=<another tenant's node>`.
3. `_node_for` only checked `kind` and `attrs.node_id`, so the forged token passed.
4. In the reproduction, an admin of `beta` claimed a task of `acme` (input included) and reported a forged
   result. The coordinator applied it to `acme`'s workflow.

## Decision

### Node identities come only from enrolment
- `create_principal` accepts `kind ∈ {user, service}` only.
- `attrs.node_id` and `attrs.cert_sha256` are reserved: they are set by the platform and cannot be supplied
  by an admin.
- `_node_for` also requires that the credential is **the** principal recorded on the node row
  (`uao_nodes.principal_id`), with the same tenant. This neutralises any forged node principal that was
  created before the fix, without a migration.

### mTLS certificate binding
- **Server:**
  - `--ssl-client-ca` / `UAO_TLS_CLIENT_CA` enables client certificate verification against the node CA.
  - Verification is optional by default, so human and API tokens keep working over plain TLS.
  - `--ssl-client-cert-required` / `UAO_TLS_CLIENT_CERT_REQUIRED=1` refuses connections without a
    certificate.
- **Fingerprint source:**
  - A uvicorn protocol subclass (`security.workload_identity.PeerCertH11Protocol`) fingerprints the
    TLS-verified peer certificate as SHA-256 of the DER.
  - It puts the fingerprint in `scope["extensions"]["uao.tls"]` and always overwrites that slot.
  - Headers are never read, the same rule ADR-0028 applies to client IPs.
- **Binding:**
  - A node that enrolls over mTLS gets `attrs.cert_sha256` on its credential.
  - `authenticate()` then refuses the token on a connection with no certificate
    (`client_certificate_required`) or with a different certificate (`client_certificate_mismatch`).
  - A malformed stored binding fails closed.
  - Denials are audited and rate-limited, as in ADR-0028.
- **Legacy nodes:** a node enrolled without a certificate is bound on a re-registration over mTLS
  **only if the certificate names the node**: its subject CN, a SAN DNS name or a SAN URI must equal the
  `node_id`. The binding is audited as `node.certificate_bound`.
  - Otherwise the re-registration is refused with 403 (`certificate_does_not_name_node`), audited as
    `node.certificate_bind_refused`, and the credential stays unbound.
  - Reason (review finding on PR #26): with trust-on-first-use, anyone holding a stolen unbound token and
    any certificate from the same CA could bind the credential to their own certificate and lock the
    real node out.
  - The names are read from the TLS layer (`SSLObject.getpeercert()` of the verified certificate), never
    from headers.
- **Existing bindings** are never replaced by re-registration. Rotation means draining, deregistering and
  re-enrolling with the new certificate.
- **`UAO_NODE_REQUIRE_CLIENT_CERT=1`:**
  - Enrolment without a client certificate is refused with 401.
  - Unbound node credentials are refused, so deployments can turn bearer-only nodes off completely.
  - Migration order: enable `--ssl-client-ca` first and let the nodes re-register with certificates that name their `node_id`, which binds them. Only then
    set `UAO_NODE_REQUIRE_CLIENT_CERT=1`. With the flag already on, an unbound node is refused before it can
    bind.
- **Worker:** `--client-cert` / `--client-key` (`UAO_TLS_CLIENT_CERT` / `UAO_TLS_CLIENT_KEY`), together with
  the existing `--ca-bundle`.

## Consequences
- **Breaking (legacy migration):** re-registering an unbound node over mTLS with a certificate that does
  not name its `node_id` now returns 403 instead of binding. Issue the node a certificate with CN = `node_id`,
  or re-enrol it over mTLS.
- **Breaking:** `POST /v1/admin/principals` with `kind` other than `user`/`service`, or with `attrs.node_id`
  or `attrs.cert_sha256`, now returns 400.
- mTLS is terminated by the control plane itself. A TLS-terminating proxy in front of it would hide the
  certificate. Such a deployment needs a different trust mechanism, which is not implemented; there is no
  forwarded-certificate header support, by design.
- Certificates must be RFC 5280 conformant, including Authority and Subject Key Identifiers. Python 3.13+
  clients verify with `VERIFY_X509_STRICT`. This was found when the tests failed on 3.14 with test certificates
  that lacked the identifiers.
- Only the HTTP/1.1 h11 protocol is wrapped. With `--ssl-client-ca` the server always uses it.

## Not covered
- No CRL/OCSP. Revoking a node means deregistering it, which revokes the token; the certificate alone is
  not enough.
- No automatic certificate rotation.
- No SPIFFE IDs.

## Tests
- `tests/distributed/test_mtls_workload_identity.py`: real TLS against a real server process, with a CA,
  two node certificates and a foreign CA. Includes a worker process completing a workflow over mTLS.
- `tests/distributed/test_authz_escalation.py`
