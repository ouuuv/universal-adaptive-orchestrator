# Technical audit: PR #26 (UAO-P06-103 + UAO-P08-101)

- Audit type: `self_review_by_implementing_agent` (not `independent_human_review`).
  The account `xuuux-voox` belongs to the project owner; its earlier approval on `8ae4066` is history only.
- `audited_base_sha`: `f515a541b32a39e0762ca680d7c5beb16b3f4f58` (main)
- `audited_head_sha`: `5bcea2e713e46dc4086a096b8648dd88c4dbdefe` (code); this commit adds roadmap/CR changes only.
- Date: 2026-12-16

## Scope read
Full diff of `src/` (control.py, server.py, worker.py, connectors/process.py, security/workload_identity.py),
plus the tests and evidence listed in the PR.

## Adversarial checks and findings

| # | Question | Result |
|---|---|---|
| 1 | Can an admin mint a `node` principal or set `node_id`/`cert_sha256`? | No. `create_principal` limits kinds to user/service and refuses reserved attrs. Tested in `test_authz_escalation.py`. |
| 2 | Can a node-kind credential act for another node row? | No. `_node_for` checks `principal_id` and `tenant_id` on the node row. |
| 3 | Can a client inject a certificate fingerprint via headers or the ASGI scope? | No. The fingerprint comes only from the transport `ssl_object`. `_wrap_app` always overwrites `scope.extensions["uao.tls"]`. |
| 4 | Stolen unbound token plus any certificate from the same CA: node takeover? | Refused 403 unless CN/SAN DNS/SAN URI equals `node_id`. The refusal is audited after rollback. Mutation log: `raw/review-fix/mutation-cert-name-check.log`. |
| 5 | Bound credential used without mTLS (plain HTTP or a TLS-terminating proxy)? | Fails closed: `client_certificate_required`. |
| 6 | Can the bound certificate be replaced on re-registration? | No. The binding is set only when absent, re-read `FOR UPDATE` inside the transaction. |
| 7 | `sandbox_memory_mb` with `memory_mb=inf` | `int(inf)` would raise OverflowError. Not reachable today because `limits.normalise_resources` rejects non-finite values at submission and the claim path copies the validated `need`. **Non-blocking**; hardening is noted for a later batch. |
| 8 | CPU enforcement | Reservation only, no cgroups. Documented as not covered (ADR-0029). |
| 9 | Flaky PG test `test_site_partition_store_and_forward_completes_offline` | Still open; root cause unknown. Kept in the risk register. Failed run preserved in `raw/review-fix/pg16-dist-run1-1failed.*`. |

## Re-runnable checks
- CI on `5bcea2e`: baseline-integrity, tests (py3.12), tests (py3.14), distributed-postgres,
  codeql (python / actions / javascript-typescript): all `success`.
- Local (Python 3.14.8, bwrap present, `UAO_REQUIRE_SANDBOX=1`):
  `pytest tests/distributed/test_authz_escalation.py tests/distributed/test_mtls_workload_identity.py tests/distributed/test_limits.py tests/security/test_sandbox.py`,
  0 failed. Every skip is a PostgreSQL parameter (no local PG); these run in CI `distributed-postgres`.
- Baseline: `sha256sum -c SHA256SUMS` OK, `cmp ROADMAP.csv` OK.
- `build_active_roadmap.py --check`, `roadmap_audit.py` (ok, 0 cycles, 0 missing deps), `build_traceability.py --check`: OK.

## Roadmap decision (CR-0004)
- `UAO-P08-101` stays `IN_PROGRESS` (90%). Hard dependencies `UAO-P08-001` and `UAO-P08-004` are only
  partly covered. See the coverage table in `roadmap/DEPENDENCY_CORRECTIONS.md`.
- `UAO-P06-103 → UAO-P08-101` becomes a soft dependency, with the reasoning recorded.
  `UAO-P06-103` is `DONE` against its own acceptance criterion, but not production-ready until P08-101 is DONE.

## Not tested
Multi-host mTLS, CRL/OCSP, certificate rotation, TLS through a reverse proxy.
