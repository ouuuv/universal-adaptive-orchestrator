# Phase 1 test evidence — distributed runtime

Raw pytest summaries (`-rA`, every test listed with its outcome). Local paths
replaced by `<venv>` / `<tmp>`; nothing else edited. CI JUnit artefacts for the
same tests are attached to the GitHub Actions runs of PR #7 (jobs
`tests (py3.12)`, `tests (py3.14)`, `distributed-postgres`).

## Environment (local run, 2026-12-13)
- Linux 6.1, 2 vCPU, ~8 GB RAM, one host, shared with other workloads
  (timings in these logs are **not** performance measurements).
- Python 3.12.15 with psycopg 3.3.10 and a local PostgreSQL 16.2 (pgserver);
  Python 3.14.8 without a PostgreSQL server (PostgreSQL variants skipped there).
- Code: branch `phase1/distributed-runtime` on top of `ede2620` (working tree as committed in PR #7).

## Results
| File | Command | Result |
|---|---|---|
| `pytest-py312-summary.txt` | `python -m pytest -rA -p no:cacheprovider` | 155 passed (78 legacy + 77 distributed on SQLite **and** PostgreSQL 16) |
| `pytest-py314-summary.txt` | same, Python 3.14 | 125 passed, 30 skipped (PostgreSQL variants: no server in that venv) |
| repetition | `pytest tests/distributed/test_cluster_processes.py` ×3 (SQLite + PostgreSQL) | 3/3 runs green (18, 20, 20 tests — the file grew between runs) |

One flaky assertion was found and fixed during this phase: the multi-replica
test first read partition ownership from three replicas' `/v1/ready` at
different instants and could observe a partition mid-rebalance (7 of 8 owned).
The test now reads the authoritative `uao_partitions` table once. This was a
test-side race, not a fencing violation (the per-epoch single-owner property is
checked separately by `test_concurrent_coordinators_never_commit_with_two_owners`).

## What the distributed tests measure
| Mandate A-12 item | Test(s) | Measured at |
|---|---|---|
| 2 — multiple control-plane replicas / split brain | `test_multi_replica_crash_and_pause_failover_without_duplicates` (3 OS processes, kill -9, SIGSTOP > TTL, SIGCONT), `test_partition_ownership_and_fencing_rejects_stale_owner`, `test_concurrent_coordinators_never_commit_with_two_owners` | store: one `task.succeeded` per task; one owner per (partition, epoch); epochs monotonic |
| 3 — multiple worker processes | all `test_cluster_processes.py` tests (separate `uao worker` processes) | — (separate hosts/VMs: **untested**) |
| 4 — worker loss, lease expiry, reroute, no duplicate effect | `test_worker_kill_reroutes_and_resumes_from_checkpoint`, `test_side_effect_not_duplicated_after_worker_crash[crash_after_effect|crash_after_begin]`, `test_stale_report_after_reclaim_is_stored_but_not_applied` | external sink request count == 1; resume from checkpoint > 0 |
| 5 — site partition: safe stop / store-and-forward | `test_site_partition_safe_stop_then_reroute`, `test_site_partition_store_and_forward_completes_offline` | real TCP link cut via proxy |
| 6 — partial DAG failure, connector failure | `test_retry_with_backoff_then_fail`, `test_saga_compensation_runs_in_reverse` | DB/broker outage: **untested** |
| 7 — idempotency, dedupe, outbox/inbox, DLQ, checkpoint | `test_outbox_*`, `test_inbox_deduplicates`, `test_submission_idempotency_key`, checkpoint tests | webhook sink |
| 8 — tenant isolation / escalation / SSRF (partial) | `test_tenant_isolation_and_role_checks`, `test_two_person_approval_with_scope_binding`, `tests/distributed/test_egress.py` | prompt injection / secret leak: Phase 3 |
| 11 — backup + restore (partial) | `test_backup_restore_roundtrip` (incl. cross-dialect) | RPO/RTO: **not measured** |
