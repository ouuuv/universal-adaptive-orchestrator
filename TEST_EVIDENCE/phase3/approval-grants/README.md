# Signed approval grants (ADR-0027) — test evidence

## Environment
Linux, 2 vCPU, ~7 GB RAM, **one host**; Python 3.14 and 3.12, SQLite, cryptography 51.0.1. OT plant is
the **simulator** only (no real fieldbus/PLC). The PostgreSQL variants of the control-plane tests run in
the CI job `distributed-postgres`. Evidence level: code + tests + local run + CI on the PR head; not
staging, not real OT.

## Tests
| Test | Checks |
|---|---|
| `test_approval_grants.py::test_verifier_accepts_a_valid_grant_and_rejects_tampering` | payload/signature/prefix tampering, unknown key, non-canonical payload → `APPROVAL_INVALID`; missing → `APPROVAL_REQUIRED` |
| `::test_verifier_enforces_the_validity_window` | expired, future, too-long TTL; skew tolerance |
| `::test_binding_compares_every_field_exactly` | request id, site, tag, value, operation, missing keys |
| `::test_signing_key_file_is_private_and_never_overwritten` | 0600, no overwrite, refuses a group-readable (0640) key |
| `::test_gateway_refuses_unsigned_or_forged_approval_references` | **regression**: invented `approval_ref` (accepted before), garbage grant, foreign key; plant unchanged |
| `::test_gateway_refuses_grants_bound_to_something_else` (5 cases) | value, tag, request, site, operation mismatch → `APPROVAL_MISMATCH` |
| `::test_gateway_refuses_expired_grants_and_mismatching_refs` | `APPROVAL_EXPIRED`; `approval_ref` ≠ grant |
| `::test_one_approval_authorises_one_request_even_across_restarts` | `APPROVAL_REUSED`; after restart (same audit log) replay is not applied again, `write_status` applied, reuse still refused; audit chain valid |
| `::test_control_plane_signs_a_grant_bound_to_the_approved_dispatch` (sqlite/pg) | dispatch carries a grant verifiable with the public key, bound to approval/workflow/request/input |
| `::test_no_grant_without_a_signing_key_or_an_approved_approval` (sqlite/pg) | no key → no signer; no approval → no grant |
| `::test_keygen_cli_creates_a_key_the_gateway_config_accepts` | `uao approval-keygen` output accepted by `load_config`; private key never printed |
| `test_ot_gateway.py` (updated) | helper sends real grants; config rejects missing/bad/mismatching keys and unsafe TTL/skew; one approval per request |
| `test_scenarios.py::test_factory_*` (updated) | end to end through real server + worker processes: control plane signs, gateway verifies, setpoint applied once |

## Results (local)
- Before (old `src/uao/ot/gateway.py`, new tests): the 8 gateway tests fail (forged reference was accepted).
- After: 15/15 pass, 5 repeated runs; `test_ot_gateway.py` and the factory scenarios pass on SQLite.
- Full suites py3.14/py3.12: see the PR description (6 known local bubblewrap failures, same on `main`).
