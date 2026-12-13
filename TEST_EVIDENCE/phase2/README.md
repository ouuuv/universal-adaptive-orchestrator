# Phase 2 test evidence — enterprise/factory, human tasks, OT gateway

Raw pytest summaries (`-rA`, every test listed with its outcome). Local paths
replaced by `<venv>` / `<tmp>` / `<repo>`; nothing else edited. CI JUnit artefacts
for the same tests are attached to the GitHub Actions runs of the Phase 2 PR
(jobs `tests (py3.12)`, `tests (py3.14)`, `distributed-postgres`).

## Environment (local run, 2026-12-13)
- Linux 6.1, 2 vCPU, ~8 GB RAM, one host, shared with other workloads
  (timings are **not** performance measurements).
- Python 3.12.15 (fastapi 0.168.0, httpx 0.29.0, pytest 9.2.0, psycopg 3.3.10)
  with a local PostgreSQL 16 (pgserver); Python 3.14.8 without a PostgreSQL
  server (PostgreSQL variants skipped there).
- Code: branch `phase2/enterprise-ot` after merging `origin/main` at `d96824d`
  (commit `4ac070b` plus the documentation-only changes of the same PR).

## Results
| File | Command | Result |
|---|---|---|
| `pytest-py312-summary.txt` | `PYTHONPATH=src python -m pytest -rA -p no:warnings -p no:cacheprovider tests` | 221 passed (78 legacy + 143 distributed, each distributed test on SQLite **and** PostgreSQL 16) |
| `pytest-py314-summary.txt` | same, Python 3.14 | 175 passed, 46 skipped (PostgreSQL variants: no server in that venv) |

New in Phase 2 (counts on py3.12, both store backends where parametrised):
`test_domain_inproc.py` 25, `test_ot_gateway.py` 28, `test_scenarios.py` 8,
`test_http_routes.py` 5.

## What the Phase 2 tests measure
| Mandate item | Test(s) | Measured at |
|---|---|---|
| A-6d knowledge plane with provenance | `test_provenance_trust_and_fact_supersession` | stored facts carry source/owner/time/scope/trust; superseded facts kept |
| A-7 entity model, cross-process links, human tasks | `test_domain_inproc.py` | store rows, audit events, API status codes |
| A-8 / A-12.13 OT gateway | `test_ot_gateway.py` | gateway HTTP responses (403/409/422), plant simulator state, gateway audit chain; gateway runs as a separate OS process |
| A-12.12 enterprise scenario | `test_enterprise_procure_to_pay`, `test_enterprise_budget_exceeded_stops_before_any_erp_call` | ERP simulator state: exactly 1 PO after a response dropped after commit (reconciled via `request_status`) |
| A-12.12 factory scenario | `test_factory_alarm_to_maintenance_quality_setpoint_delivery`, `test_factory_setpoint_refused_by_plant_interlock` | plant simulator setpoint; approvals from both `site_owner` and `safety_officer`; refusal by plant interlock |

## Not measured / untested
- Real PLCs, OPC UA, MQTT, real ERP systems: **untested** (simulators only).
- Notifications for human tasks: **not implemented**.
- Multi-host runs: **untested**.
