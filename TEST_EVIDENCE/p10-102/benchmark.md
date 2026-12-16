# UAO-P10-102: reproducible single-host performance benchmark

Acceptance: "p50/p95/p99, throughput, CPU/RAM and recovery time, with a description of the environment".
Traceability: NFR-PERF (DOC-02 §8: orchestration latency p50/p95/p99 separate from model time) and
A-12.10 (graduated load, p50/p95/p99, throughput, CPU/RAM, recovery time).

- Tool: `tools/perf_bench.py`. It reuses the process harness `tests/distributed/harness.py` instead of
  duplicating it.
- Raw output of the recorded run (`raw/`; an earlier full run is kept as supplementary evidence in `raw-prev-679ac8f/`):
  - `raw/result.json`: every per-repeat measurement, the environment and the configuration.
  - `raw/report.md`: tables generated from the JSON.
  - `raw/run.log`: console output.
  - `raw/command.txt`: the exact command.
- Integrity: `SHA256SUMS` covers every file in this directory.
- Tests:
  - `tests/test_perf_bench.py`: statistics, `/proc` sampling, aggregation and report.
  - `tests/distributed/test_perf_bench_smoke.py`: the tool end to end on SQLite and PostgreSQL, run in CI
    by the `distributed-postgres` job.

**Scope: one host only.** Nothing here says anything about multi-host deployments, and no multi-host
support or performance is claimed. **No performance target is asserted or invented.** DOC-02 §8 lists
numbers as suggested targets, not guarantees, and no target has been approved for this project, so the
results below are measurements only. They are not compared with a threshold and are not pass/fail.

## Environment (recorded in `raw/result.json` → `environment`)

| item | value |
|---|---|
| host | 1 virtual machine (hypervisor flag set), shared/noisy neighbour possible |
| CPU | Intel Xeon @ 2.90 GHz, **2 logical CPUs** (affinity 2) |
| RAM | 7958 MB |
| OS | Ubuntu 26.04.1 LTS, kernel 6.1.155, x86_64 |
| Python | 3.14.8 (venv), psycopg 3.3.10 |
| SQLite | 3.53.1, file database in WAL mode |
| PostgreSQL | 18.7 (Ubuntu package), local, TCP 127.0.0.1, default server settings. CI uses PostgreSQL 16; these numbers are for 18.7 |
| project | `uao` 0.1.0. `result.json` records `git_sha` `8e1db232930c9abac779c7d351cf85ab2718393c` (this PR branch on top of main `bb2438e5`) with `git_dirty: true`: the only code change was the uncommitted Python 3.12 sampler fix in `tools/perf_bench.py`, which is committed in the next commit. The evidence files were also uncommitted |
| code that produced the numbers | `tools/perf_bench.py` sha256 `46e3ff78…9f54bc9`, `tests/distributed/harness.py` sha256 `b54f122f…4dfe` (full hashes in `result.json`; identical to the files committed in this PR) |
| run | 2026-12-16 15:04:00Z → 15:20:46Z, load average at start 0.48 |

### Earlier full run (supplementary, `raw-prev-679ac8f/`)

- This is a complete run of the same configuration, made 40 minutes earlier: 14:24:22Z → 14:41:26Z, tool sha256 `2a0fe36d…faa7f0`, committed at `679ac8f`.
- That tool version failed on Python 3.12: `ResourceSampler._stop` shadowed `threading.Thread._stop` (CI failure on PR #31). The only code difference between the two runs is renaming that attribute, which does not change any measurement.
- The earlier run is kept because it contains the one slow worker recovery (10.5 s, see the findings below). Its other numbers agree with the recorded run, with throughput and latency medians within a few percent.
- Primary evidence is `raw/`; `raw-prev-679ac8f/` is supplementary.

## What runs and how it is measured

- **Topology.** 1 control-plane replica (`uao server`) and 2 workers (`uao worker`, 4 slots each, 8 slots in
  total), as real OS processes over real HTTP against a real database.
  - The runtime uses its default timing (`RuntimeConfig.from_env` defaults), not the shortened test values:
    tick 0.2 s, partition TTL 5 s, lease TTL 10 s, node TTL 15 s, 16 partitions.
  - A unit test keeps the tool's values in sync with the code.
- **Workload.** Closed-loop clients. Each client thread submits one workflow, then polls
  `GET /v1/workflows/{id}` every 0.05 s until it is terminal, then submits the next.
  - A workflow is a chain of 3 dependent `uao.builtin.uppercase` tasks: no model and no external service.
  - The load generator runs **on the same 2-CPU host** as the system under test, and its CPU is reported
    separately (`client`).
- **Graduated load.** 1, 4, 8, 16 and 32 concurrent clients.
  - Each level has a **10 s warm-up, which is discarded** (its completions are counted in
    `warmup.workflows_discarded`), followed by a **20 s measurement window**.
  - The window counts the workflows and requests whose completion was observed inside it.
- **Repeats.** **3 repeats** per store, each on a **fresh database** with freshly started processes. Tables
  show `median [min–max]` across the repeats; samples are not pooled.
- **Latency.** p50/p95/p99 use linear interpolation (type 7).
  - Client side: `submit` (POST), `poll` (GET) and `workflow_e2e_client` (submit to terminal status seen
    by polling, so it includes up to one poll interval).
  - Server side: from the store's own timestamps, read after the window.
    - `workflow_e2e_server`: created_at → finished_at.
    - `submit_to_first_enqueue`.
    - `task_dispatch_wait`: enqueued → claimed by a worker.
    - `task_apply_wait`: report received → result applied by the coordinator.
    - `worker_side_sum`: claimed → report received, summed over the workflow's tasks. This is an upper bound
      of execution time, because it includes the report's HTTP round trip.
    - **`orchestration` = server end-to-end − worker side**: the NFR-PERF quantity. This workload has no
      model, so the worker side is the whole non-orchestration part.
- **Throughput.** Successful workflows/s, tasks/s (= workflows × 3) and HTTP requests/s (submits + polls).
- **CPU and RAM.** Sampled from `/proc` every 0.25 s for each role.
  - CPU-seconds are summed over positive deltas; utilisation is shown as a % of the 2-CPU host.
  - RSS is reported as mean and max. **PSS** is also reported, because summing RSS over PostgreSQL backends
    counts shared buffers once per backend.
  - `client` is the load-generator process only, without the replica and worker children it spawned.
- **Recovery.** 3 runs per scenario on each store, under load, timed from the SIGKILL.
  - Replica: SIGKILL, then an immediate restart with the same id, port and store. Measured: until `/health`
    answers; until it is ready and owns all 16 partitions; until a new probe workflow SUCCEEDED; until the
    workflows in flight at the kill are terminal.
  - Worker: SIGKILL of one worker, then an immediate restart with the same credential. Measured: until the
    new process re-registers (a `re-registered` node event, which only the new process can create); until
    the restarted node has finished a task it claimed after the restart (from the store's `closed_at`);
    until a new probe workflow SUCCEEDED (any worker may serve it); until in-flight workflows are terminal.
  - Not included: supervisor restart delay, failure-detection time and operator time. The restart is issued
    as soon as the killed process is reaped: within 10 ms, or ≈ 75 ms for the PostgreSQL replica, whose
    reap takes longer (`kill_to_restart_issued_s` in the JSON).

## Results (from `raw/report.md`; median [min–max] over 3 repeats)

### Throughput

| clients | SQLite wf/s | SQLite tasks/s | SQLite req/s | PG wf/s | PG tasks/s | PG req/s |
|---|---|---|---|---|---|---|
| 1 | 1.25 [1.25–1.25] | 3.75 | 18.6 | 1.25 [1.25–1.25] | 3.75 | 18.2 |
| 4 | 5.00 [5.00–5.00] | 15.00 | 70.8 | 5.05 [5.00–5.05] | 15.15 | 69.2 |
| 8 | 10.00 [10.00–10.00] | 30.00 | 131.2 | 10.05 [10.05–10.15] | 30.15 | 122.7 |
| 16 | **13.25** [13.15–13.40] | 39.75 | 210.1 | **10.60** [10.50–10.75] | 31.80 | 173.1 |
| 32 | 10.65 [10.55–10.75] | 31.95 | 259.8 | 7.00 [6.45–7.75] | 21.00 | 213.8 |

Across the 30 measurement windows there were 0 failed workflows, 0 client errors and 0 non-2xx responses.

### End-to-end and orchestration latency (ms)

| clients | SQLite e2e server p50 / p95 / p99 | SQLite orchestration p50 / p95 / p99 | PG e2e server p50 / p95 / p99 | PG orchestration p50 / p95 / p99 |
|---|---|---|---|---|
| 1 | 768 / 789 / 792 | 736 / 762 / 766 | 759 / 788 / 794 | 722 / 751 / 762 |
| 4 | 764 / 788 / 793 | 711 / 743 / 752 | 745 / 802 / 813 | 682 / 735 / 761 |
| 8 | 747 / 786 / 800 | 680 / 726 / 740 | 730 / 834 / 964 | 632 / 738 / 843 |
| 16 | 1208 / 1392 / 1430 | 1106 / 1299 / 1354 | 1389 / 1740 / 1866 | 1236 / 1587 / 1706 |
| 32 | 2865 / 3393 / 3607 | 2665 / 3183 / 3388 | 4288 / 4807 / 4934 | 4011 / 4493 / 4669 |

### API latency, 1 → 32 clients (ms)

| store | submit p95 | poll p95 |
|---|---|---|
| SQLite | 13 → 144 | 11 → 120 |
| PostgreSQL | 14 → 175 | 12 → 149 |

All stages (`submit_to_first_enqueue`, `task_dispatch_wait`, `task_apply_wait` and `worker_side_sum`) are in `raw/report.md`.

### CPU and memory at 16 clients (near the throughput peak; all levels in `raw/report.md`)

| role | SQLite CPU % host | SQLite RSS max MB | SQLite PSS max MB | PG CPU % host | PG RSS max MB | PG PSS max MB |
|---|---|---|---|---|---|---|
| replica | 66.2 | 85.9 | 75.0 | 63.7 | 82.4 | 69.3 |
| workers (2) | 3.3 | 103.1 | 76.7 | 3.0 | 103.0 | 77.5 |
| postgres (all backends) | — | — | — | 9.2 | 2434 (shared buffers counted per backend) | 254.8 |
| client (load generator) | 9.4 | 69.5 | 55.1 | 12.0 | 71.3 | 55.8 |

### Recovery (seconds after SIGKILL; 3 runs per scenario, 0 in-flight workflows lost, 0 missing measurements)

| step | SQLite | PostgreSQL |
|---|---|---|
| replica: `/health` answers | 0.55 [0.55–0.55] | 0.67 [0.65–0.69] |
| replica: ready, owns all 16 partitions | 5.13 [4.95–5.14] | 5.06 [5.03–5.09] |
| replica: new workflow SUCCEEDED | 5.52 [5.35–5.54] | 5.30 [5.29–5.32] |
| replica: in-flight workflows terminal | 5.53 [5.36–5.54] | 5.31 [5.30–5.33] |
| worker: new process re-registered | 0.36 [0.35–0.44] | 0.41 [0.37–0.42] |
| worker: restarted node finished a new task | 0.73 [0.73–1.54] | 0.70 [0.55–0.74] |
| worker: new workflow SUCCEEDED (any worker) | 0.74 [0.74–0.74] | 0.77 [0.72–0.83] |
| worker: in-flight workflows terminal | 0.76 [0.75–1.63] | 0.80 [0.77–0.87] |

In the earlier run (`raw-prev-679ac8f/`), one of the 6 worker recoveries (SQLite, repeat 3) took **10.54 s** until the restarted node finished a task and **10.58 s** until the in-flight work was terminal. Across both runs, that is 1 slow case in 12 worker recoveries.

## Interpretation (what the numbers show on this host, and what they do not)

1. **At low load, latency is dominated by the runtime's polling intervals, not by work.**
   - At 1–8 clients, a 3-task workflow takes about 730–770 ms server-side (p50), of which the worker side is only 28–93 ms.
   - Each task waits for the coordinator tick (0.2 s). This shows as `task_apply_wait` p50/p95 of about 110–160 / 175–185 ms.
   - Each task also waits for the worker claim poll (0.1 s when idle). This shows as `task_dispatch_wait` p95 of about 95–120 ms.
   - The first enqueue also waits for a tick.
   - So low-load latency is a function of `UAO_TICK_INTERVAL` and the worker poll, not of CPU cost.
2. **Throughput grows linearly up to 8 clients and peaks around 16.**
   - The peak is about 13.25 wf/s on SQLite and 10.6 wf/s on PostgreSQL 18.7.
   - It then **decreases at 32 clients**, to 10.65 and 7.0 wf/s, while latency rises steeply. The queueing is visible in `task_dispatch_wait` p50: on SQLite 48 ms at 8 clients, 215 ms at 16 and 724 ms at 32.
   - At 16–32 clients the host CPU is close to fully used: the replica uses 64–75% of the 2-CPU host, the load generator another 9–14%, and PostgreSQL about 8–9%. The load generator therefore competes with the system under test.
   - The decrease past the peak coincides with more poll traffic: requests/s keep rising while workflows/s fall.
   - **The cause was not isolated.** Candidates are replica CPU, the GIL, client polling and database contention. Isolating it needs a profile or a load generator on another machine.
3. **The PostgreSQL numbers are lower than SQLite here.** That is not a statement about PostgreSQL in general: the server ran with default settings, on the same 2 CPUs, at version 18.7 rather than the 16 used in CI.
4. **Replica recovery takes about 5.3–5.5 s, and readiness waits for the partition TTL.**
   - `/health` answers after about 0.55–0.67 s, which is the process start.
   - Owning all partitions takes about `UAO_PARTITION_TTL` (5 s). Even with the same id, the restarted replica gets its partitions back only after the leases written by the killed process expire.
   - Measured consequence: with the defaults, a single-replica deployment cannot accept writes for about 5 s after a crash, plus the supervisor's restart delay, which is not measured here.
5. **Worker recovery is usually under 1.7 s, but 1 run in 12 took 10.5 s. This is reported, not hidden.**
   - Cause, from the code:
     - On re-registration, the new process does not release the dispatches still LEASED to its node id by the killed process.
     - `claim()` computes free slots as `slots − held`, and `held` counts those stale leases.
     - The tasks are reclaimed only when the lease expires (`UAO_LEASE_TTL` = 10 s, `coordinator._reclaim_expired`).
   - So the in-flight work of a killed worker, and part of the restarted worker's capacity, can wait up to the lease TTL.
   - Other workers keep serving new work meanwhile: a new workflow succeeded within 0.6–1.4 s in every run.
   - This is recorded as a finding for follow-up. Runtime behaviour was **not** changed in this item.
6. **Memory is small and stable.**
   - The replica stays under 93 MB RSS at every level, and each worker under 53 MB RSS.
   - PostgreSQL's PSS grows with load, from about 190 MB at 1 client to about 300 MB at 32. Its RSS sum (up to 3.8 GB) counts shared buffers once per backend, so it does not represent real memory use.
7. **Variance across repeats is low at 1–16 clients:**
   - Throughput spread (min–max) stays within 2.4%.
   - End-to-end p95 spread stays within 3.3% on SQLite and 10.3% on PostgreSQL.
   - At PostgreSQL 32 clients it is larger: throughput 6.45–7.75 wf/s, which is 18.6%.
   - The host is a shared VM, so noise from neighbours cannot be controlled.

## Not measured / limitations (documented, not hidden)

- **Multi-host:** not measured. The replica, workers, database and load generator share one 2-CPU host.
- **Load generator on the same host:** it consumes 2.5–14% of the host, which is reported per level.
  Results with a separate load host would differ.
- **Single replica only:** multi-replica throughput and failover time under partition rebalancing are not
  measured here. Failover correctness is covered by existing tests.
- **Workload:** only a trivial built-in capability. It has no model, so model time is zero and orchestration
  is separated from worker-side time instead. There are no effects, approvals or large payloads.
- **Recovery:** supervisor restart delay, failure detection (node TTL 15 s for a worker that is not
  restarted) and database failover are not measured. The restart is immediate.
- **Open-loop / arrival-rate load:** not measured. Closed-loop clients hide coordinated-omission effects;
  client-side latency includes up to one poll interval (50 ms).
- **PostgreSQL:** default server configuration, untuned, version 18.7 (CI uses 16).
- **CPU sampling:** CPU sampling slows down when the host is saturated: 52–54 samples instead of about 80 in the
  PostgreSQL 32-client windows. CPU-seconds are cumulative counters, so they stay exact; mean RSS and PSS
  are averaged over fewer points.
- The workers report version `0.2.0`. This is the harness default (`tests/distributed/harness.py`), not the
  package version (0.1.0).

## How to reproduce

The exact command is in `raw/command.txt`. A shorter run, for example
`--levels 1,8 --warmup 2 --duration 5 --repeats 1`, finishes in about 2 minutes. Re-running writes a new
`result.json` with this host's environment, the code hashes and every raw measurement. On another machine
the numbers will differ, and they are only comparable together with their `environment` block.

## Review status

The implementing agent verified this work itself (`self_review_by_implementing_agent`). It is **not** an
independent review.
