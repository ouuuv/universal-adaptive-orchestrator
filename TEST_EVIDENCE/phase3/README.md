# Phase 3a test evidence — sandbox, SBOM, audit anchoring, ABAC

Raw pytest summaries (`-rA`, every test listed with its outcome). Local paths
replaced by `<venv>` / `<tmp>` / `<repo>`; nothing else edited. CI JUnit artefacts
and per-Python SBOMs are attached to the GitHub Actions runs of the Phase 3a PR
(jobs `tests (py3.12)`, `tests (py3.14)`, `distributed-postgres`).

## Environment (local run, 2026-12-13)
- Linux 6.1, 2 vCPU, ~8 GB RAM, one host, shared with other workloads
  (timings are **not** performance measurements). bubblewrap 0.11.1 with
  unprivileged user namespaces available.
- Python 3.12.15 with a local PostgreSQL 16 (pgserver); Python 3.14.8 without a
  PostgreSQL server (PostgreSQL variants skipped there).
- Code: branch `phase3/security` based on `main` at `175c77c` (working tree of the Phase 3a PR).

## Results
py3.12: **254 passed** (SQLite + PostgreSQL 16). py3.14: **198 passed, 56 skipped** (PostgreSQL variants; no server in that venv).

| File | Command |
|---|---|
| `pytest-py312-summary.txt` | `PYTHONPATH=src python -m pytest -rA -p no:warnings -p no:cacheprovider tests` |
| `pytest-py314-summary.txt` | same, Python 3.14 |

New in Phase 3a: `tests/security/test_sandbox.py` 10, `tests/security/test_sbom.py` 2,
`tests/distributed/test_audit_anchor.py` 6 × 2 stores, `tests/distributed/test_abac.py` 1 + 4 × 2 stores.
The sandbox tests ran (not skipped) on both Python versions.

## What the Phase 3a tests measure
| Mandate item | Test(s) | Measured at |
|---|---|---|
| A-12.9 no network from sandbox | `test_no_network_even_to_host_loopback` | a TCP listener on the host loopback receives no connection; the sandboxed process reports a connect error |
| A-12.9 no host access | `test_host_files_secrets_and_env_are_invisible`, `test_readonly_binds_cannot_be_modified` | a secret file in the host tmp dir and a secret env var are not readable; writes to bound paths fail; host files unchanged |
| A-11 resource limits | `test_cpu_memory_and_wall_clock_limits`, `test_background_children_do_not_survive_the_sandbox` | kill signal / timeout flags in the result; no surviving child process |
| fail closed | `test_fails_closed_without_bubblewrap` | `SandboxUnavailable` raised; weak mode only when explicitly allowed |
| quarantine import | `test_quarantined_import_is_tested_only_in_isolation`, `test_failing_isolation_test_keeps_state_and_is_audited` | importer state (INSPECTED → TESTED or unchanged) and audit events |
| SBOM | `test_sbom.py` | CycloneDX 1.5 structure, purl/hash per component, `--check` |
| A-11 protected audit | `test_audit_anchor.py` | tail truncation and full rewrite with recomputed hashes are reported only with anchors; edited anchor lines → `bad_mac`/`anchor_chain_broken`; `uao audit-verify` exit codes 0/2 |
| A-11 / FR-10 ABAC | `test_abac.py` | NotFound/Forbidden per read and write path; filtered children/relations; `hidden_by_policy`; export refusal; OT approval refused for an approver of another site |

## Not measured / untested
- seccomp filtering and process-count limits: **not implemented** (ADR-0021).
- gVisor/Firecracker/containers: **untested** (Docker unavailable).
- Audit witness POST and WORM storage for anchors: **untested**.
- Vulnerability scan of the SBOM: **not a gate**.
- Prompt-injection tests (part of A-12.8): **not done**.
