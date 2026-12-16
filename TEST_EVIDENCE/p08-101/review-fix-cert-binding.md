# UAO-P08-101 review follow-up: binding legacy node certificates

## Finding
The `xuuux-voox` review of PR #26 (on head `8ae4066`) found the following.

An unbound node credential (a node enrolled without a client certificate) was bound to the first valid certificate presented when the node re-registered over mTLS (trust on first use). Someone holding a stolen unbound token and any certificate from the same node CA could therefore:
- bind the credential to their own certificate;
- lock the real node out, because its token would then be refused on its own connection.

Status:
- Statically identified (review).
- Reproduced: the new test's hijack step returns 200 with the old rule. See the mutation check below.
- Fixed and regression-tested.

## Fix
- **The rule:** an unbound node credential is bound on re-registration **only if the certificate names the node**. Its subject CN, a SAN DNS name or a SAN URI must equal the `node_id`.
- **Otherwise:**
  - The call is refused with 403 (`certificate_does_not_name_node`).
  - The credential stays unbound.
  - The refusal is audited as `node.certificate_bind_refused` in its own transaction, so the audit row survives the rollback.
- **Where the names come from:** the TLS layer only. `PeerCertH11Protocol` reads `SSLObject.getpeercert()` of the verified certificate and stores the names next to the fingerprint in `scope["extensions"]["uao.tls"]`, a slot that is always overwritten. Headers are never read.
- **Unchanged:**
  - Enrolment binding: a fresh single-use enrolment token over mTLS still binds the presented certificate.
  - Existing bindings are never replaced.
  - `UAO_NODE_REQUIRE_CLIENT_CERT=1` behaves as before.
- **Breaking, for the legacy migration only:** a legacy node needs a certificate with CN = `node_id`, or a re-enrolment over mTLS. This is documented in ADR-0030.

Files:
- `src/uao/security/workload_identity.py`: `cert_names`, `names_node`, `peer_cert_names`, names in the scope.
- `src/uao/distributed/server.py`: passes the names to `register_node`.
- `src/uao/distributed/control.py`: the rule and the refusal audit.
- `ARCHITECTURE_DECISIONS/0030-node-workload-identity-mtls.md`.
- `tests/distributed/test_mtls_workload_identity.py`.

## Tests
- `test_unbound_legacy_node_is_bound_only_to_a_certificate_naming_it` replaces `test_unbound_legacy_node_is_bound_on_first_mtls_reregistration`. It uses real TLS against a real server process.
  1. The node enrols without a certificate.
  2. A hijack attempt with another CA-signed certificate gets 403. The node stays usable, without a certificate and with that certificate, since it is still unbound.
  3. A certificate with CN = `node_id` binds the credential.
  4. After binding, no certificate or the other certificate gets 403, and its own certificate gets 200.
  5. Exactly one `node.certificate_bind_refused` row is audited, with the presented fingerprint. `node.certificate_bound` is present, and `audit verify` passes.
- `test_cert_names_from_parsed_peer_certificate` is a unit test of the name extraction: CN, SAN DNS and SAN URI are included, IP SANs are not.
- **Mutation check:** with the name check disabled (`and False:`), the test fails because the hijack returns `200 == 403`. The log is `raw/review-fix/mutation-cert-name-check.log`.

## Local runs
- **Base:** `729341b`, the merge of main into `feat/p06-103-complete`, plus this change.
- **Environment:** Linux 6.1.155, Python 3.12.15 / 3.14.8, PostgreSQL 16.16.
- **Script:** `raw/review-fix/run.sh`.

| Run | Tests | Passed | Failed | Skipped |
|---|---|---|---|---|
| full py3.12 | 557 | 378 | 0 | 179 |
| full py3.14 | 557 | 378 | 0 | 179 |
| PG16 `tests/distributed`, first run | 466 | 293 | **1** | 172 |
| PG16 `tests/distributed`, clean re-run (nothing else running) | 466 | 294 | 0 | 172 |

**About the PG16 failure in the first run:**
- The failing test was `test_cluster_processes.py::test_site_partition_store_and_forward_completes_offline[postgresql]`, with `assert t["attempt"] == 1` getting 2.
- It is a timing-sensitive network-partition test with no TLS or certificates involved.
- During that run, other test processes ran on the same host in parallel, for the #27 follow-up.
- It then passed 6 of 6 times in isolation (`raw/review-fix/rerun-store-and-forward.log`), and in the clean full re-run.
- The failed run is kept as `pg16-dist-run1-1failed.*`. It is recorded as a load-related flake and has not been fixed.

Previous counts on `8ae4066` were 377/0/179 and 293/0/172. This change adds 1 unit test, which is not store-parameterised. The legacy binding test was replaced one for one.
