# Context and time rules on principals (ADR-0028): test evidence

## Environment
- Linux, 2 vCPU, about 7 GB RAM, **one host**. Python 3.14 and 3.12, SQLite, system IANA tz database.
- The PostgreSQL variants of the control-plane and HTTP tests run in the CI job `distributed-postgres`.
- HTTP tests use the in-process FastAPI `TestClient` with an explicit socket-peer address. No real
  network, reverse proxy or IdP is involved.
- Evidence level: code, tests, local run and CI on the PR head. Not staging, not production, not an
  external IdP.

## Tests (`tests/distributed/test_access_context.py`, 36 cases)
| Test | Checks |
|---|---|
| `test_malformed_rules_are_rejected` (21 cases) | naive datetimes, non-string instants, `not_before >= not_after`, empty/oversized window lists, bad `HH:MM`, `24:00` as start, zero-length window, missing/unknown tz, bad day names, unknown keys, empty/str/host-bit/garbage/**integer** networks. The integer case found a real gap: `ip_network(7)` was accepted as `0.0.0.7/32`. |
| `test_well_formed_rules_validate` | full, valid combination |
| `test_principals_without_rules_are_unaffected` | legacy principals, including those with sites/clearance only |
| `test_validity_bounds_are_half_open` | `[not_before, not_after)` across offsets |
| `test_window_uses_the_local_time_zone_and_exclusive_end` | Asia/Riyadh local time, end exclusive, unlisted day |
| `test_overnight_window_belongs_to_the_day_it_starts` | Fri 22:00 to Sat 06:00. Sat night and Fri morning are not covered. |
| `test_window_follows_daylight_saving_changes` | Europe/Berlin CET vs CEST |
| `test_any_matching_window_is_enough_and_24_00_covers_the_whole_day` | multiple windows, `24:00` |
| `test_source_networks_use_the_peer_address_and_fail_closed` | IPv4, IPv6, IPv4-mapped; unknown/non-IP peer denies |
| `test_malformed_stored_rules_deny_instead_of_allowing` | rules that bypassed validation deny (`invalid_access_context`) |
| `test_control_plane_rejects_malformed_rules_at_creation` (sqlite/pg) | 400 at creation |
| `test_authenticate_enforces_time_rules_and_audits_denials_without_flooding` (sqlite/pg) | allow inside the window, deny outside it and after expiry. Five repeated denials produce **one** audit record per reason, `outcome=denied`. |
| `test_expiry_also_binds_admins_and_legacy_principals_are_unaffected` (sqlite/pg) | expired admin denied; site-only principal unaffected and needs no client IP |
| `test_network_restricted_principal_is_denied_when_the_peer_is_unknown` (sqlite/pg) | allowed peer accepted; unknown and foreign peers denied |
| `test_http_routes_use_the_socket_peer_not_forwarding_headers` (sqlite/pg) | `/v1/workflows`, `/v1/approvals`, `/v1/audit`, `/v1/nodes`: a spoofed `X-Forwarded-For`/`X-Real-IP` from outside gets 403 `source_network_not_allowed`; an unrestricted admin from the same peer is unaffected |
| `test_http_rejects_malformed_rules` (sqlite/pg) | HTTP 400 |

## Local runs
- `pytest tests/distributed/test_access_context.py`: 36 passed, run 3 times on each of py3.14 and py3.12.
- Neighbouring suites unchanged: `test_abac.py`, `test_http_site_scope.py`, `test_core_inproc.py`,
  `test_site_scope_consistency.py`, `test_scenarios.py`.

## Not covered (limits)
- Real reverse proxies and trusted-proxy lists.
- Clock drift and NTP.
- Revoking already-running workflows when a window closes.
- External IdP claims (external blocker).
