# UAO-P10-102: reproducible single-host performance benchmark

Acceptance: "p50/p95/p99, throughput, CPU/RAM and recovery time, with a description of the environment".
Traceability: NFR-PERF (DOC-02 §8: orchestration latency p50/p95/p99 separate from model time) and
A-12.10 (graduated load, p50/p95/p99, throughput, CPU/RAM, recovery time).

- Tool: `tools/perf_bench.py`. It reuses the process harness `tests/distributed/harness.py` instead of
  duplicating it.
- Raw output of the recorded run:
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
| project | `uao` 0.1.0 at `bb2438e5adcfb364fadf87cd7da1a4e247bd51e4` (main), plus the uncommitted tool |
| code that produced the numbers | `tools/perf_bench.py` sha256 `2a0fe36d…faa7f0`, `tests/distributed/harness.py` sha256 `b54f122f…4dfe` (full hashes in `result.json`; identical to the files committed in this PR) |
| run | 2026-12-16 14:24:22Z → 14:41:26Z, load average at start 0.48 |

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

### Throughput and end-to-end latency

| clients | SQLite wf/s | SQLite tasks/s | SQLite req/s | PG wf/s | PG tasks/s | PG req/s |
|---|---|---|---|---|---|---|
| 1 | 1.25 [1.25–1.25] | 3.75 | 18.5 | 1.25 [1.25–1.25] | 3.75 | 18.1 |
| 4 | 5.00 [5.00–5.00] | 15.00 | 70.3 | 5.05 [5.00–5.10] | 15.15 | 69.0 |
| 8 | 10.00 [10.00–10.00] | 30.00 | 133.2 | 10.10 [10.00–10.30] | 30.30 | 122.3 |
| 16 | **13.05** [13.05–13.30] | 39.15 | 205.7 | **10.75** [10.05–10.75] | 32.25 | 176.0 |
| 32 | 10.70 [9.75–10.70] | 32.10 | 256.9 | 7.85 [7.20–7.90] | 23.55 | 214.9 |

Across the 30 measurement windows: 0 failed workflows, 0 client errors and 0 non-2xx responses.

| clients | SQLite e2e server p50 / p95 / p99 (ms) | SQLite orchestration p50 / p95 / p99 | PG e2e server p50 / p95 / p99 | PG orchestration p50 / p95 / p99 |
|---|---|---|---|---|
| 1 | 770 / 792 / 793 | 739 / 765 / 767 | 758 / 784 / 788 | 719 / 746 / 750 |
| 4 | 757 / 787 / 791 | 707 / 739 / 749 | 752 / 799 / 812 | 690 / 740 / 766 |
| 8 | 748 / 786 / 793 | 683 / 725 / 744 | 726 / 822 / 928 | 630 / 736 / 847 |
| 16 | 1207 / 1389 / 1418 | 1089 / 1293 / 1324 | 1414 / 1760 / 1854 | 1262 / 1563 / 1679 |
| 32 | 2886 / 3416 / 3598 | 2669 / 3219 / 3349 | 4006 / 4549 / 4743 | 3713 / 4282 / 4479 |

API latency at 1 → 32 clients:

| store | submit p95 (ms) | poll p95 (ms) |
|---|---|---|
| SQLite | 13 → 133 | 11 → 117 |
| PostgreSQL | 12 → 175 | 14 → 150 |

All other stages (`submit_to_first_enqueue`, `task_dispatch_wait`, `task_apply_wait`, `worker_side_sum`) are
in `raw/report.md`.

### CPU and memory (16 clients, near the throughput peak; all levels in `raw/report.md`)

| role | SQLite CPU % host | SQLite RSS max MB | SQLite PSS max MB | PG CPU % host | PG RSS max MB | PG PSS max MB |
|---|---|---|---|---|---|---|
| replica | 67.0 | 86.8 | 75.5 | 64.6 | 82.8 | 69.3 |
| workers (2) | 3.3 | 103.1 | 76.7 | 3.0 | 103.1 | 77.5 |
| postgres (all backends) | — | — | — | 9.0 | 1468 (shared buffers counted per backend) | 169.5 |
| client (load generator) | 9.7 | 70.6 | 56.1 | 10.8 | 71.9 | 56.3 |

### Recovery (seconds after SIGKILL; 3 runs each, 0 in-flight workflows lost, 0 missing measurements)

| step | SQLite | PostgreSQL |
|---|---|---|
| replica: `/health` answers | 0.55 [0.53–0.56] | 0.66 [0.64–0.66] |
| replica: ready, owns all 16 partitions | 4.93 [4.92–4.95] | 5.05 [5.05–5.06] |
| replica: new workflow SUCCEEDED | 5.33 [5.32–5.35] | 5.29 [5.29–5.47] |
| replica: in-flight workflows terminal | 5.34 [5.33–5.36] | 5.31 [5.30–5.48] |
| worker: new process re-registered | 0.33 [0.31–0.35] | 0.36 [0.33–1.17] |
| worker: restarted node finished a new task | 1.16 [0.72–**10.54**] | 0.94 [0.71–1.19] |
| worker: new workflow SUCCEEDED (any worker) | 0.74 [0.59–0.74] | 0.76 [0.75–1.40] |
| worker: in-flight workflows terminal | 1.25 [0.76–**10.58**] | 1.00 [0.77–2.10] |

## Interpretation (what the numbers show on this host, and what they do not)

1. **Latency at low load is dominated by the runtime's polling intervals, not by work.**
   - At 1–8 clients, a 3-task workflow takes about 750–790 ms server-side, of which the worker side is only
     30–70 ms.
   - Each task waits for the coordinator tick (0.2 s), visible as `task_apply_wait` ≈ 125–190 ms, and for the
     worker claim poll (0.1 s when idle), visible as `task_dispatch_wait` p95 ≈ 100 ms. The first enqueue
     also waits for a tick.
   - So the low-load latency is a function of `UAO_TICK_INTERVAL` and the worker poll. It does not reflect
     CPU cost.
2. **Throughput grows linearly up to 8 clients and peaks around 16 clients.**
   - The peak is about 13 wf/s on SQLite and 10.75 wf/s on PostgreSQL 18.7.
   - It then **decreases at 32 clients** (10.7 and 7.85 wf/s) while latency rises steeply. Queueing shows up
     in `task_dispatch_wait` (SQLite p50: 48 ms at 8 clients, 223 ms at 16, 731 ms at 32).
   - At 16–32 clients the replica process uses 65–75% of the 2-CPU host, the load generator another 10–13%
     and PostgreSQL about 9%. So the host CPU is close to fully used, and the load generator competes with
     the system under test.
   - The decrease past the peak coincides with more poll traffic: requests/s keeps rising while
     workflows/s falls. **Its cause was not isolated** (replica CPU, the GIL, client polling or database
     contention). It needs a profile or a run with the load generator on another machine.
3. **The PostgreSQL numbers are lower than SQLite here.** They are not a statement about PostgreSQL in
   general: the server ran with default settings on the same 2 CPUs, at version 18.7 rather than the 16 used
   in CI.
4. **Replica recovery is about 5 s, and readiness waits for the partition TTL.**
   - `/health` answers after about 0.55–0.66 s (process start).
   - Owning all partitions takes ≈ `UAO_PARTITION_TTL` (5 s): the restarted replica, even with the same id,
     reacquires its partitions only after the leases written by the killed process expire.
   - Measured consequence: with the defaults, a single-replica deployment is unavailable for writes for
     ≈ 5 s after a crash, plus the supervisor's restart delay, which is not measured here.
5. **Worker recovery is usually under 1.3 s, but one run in six took 10.5 s (SQLite, repeat 3). This is
   reported, not hidden.**
   - Cause, from the code:
     - On re-registration, the new process does not release the dispatches still LEASED to its node id by
       the killed process.
     - `claim()` computes free slots as `slots − held`, where `held` counts those stale leases.
     - The tasks are reclaimed only when the lease expires (`UAO_LEASE_TTL` = 10 s,
       `coordinator._reclaim_expired`).
   - So in-flight work of a killed worker, and part of the restarted worker's capacity, can wait up to the
     lease TTL. Other workers keep serving new work meanwhile: a new workflow succeeded within 0.6–1.4 s in
     every run.
   - Recorded as a finding for follow-up. Runtime behaviour was **not** changed in this item.
6. **Memory is small and stable.**
   - The replica stays under 94 MB RSS at every level, and each worker under 53 MB.
   - PostgreSQL's PSS grows with load (61 MB at 1 client, ≈ 220 MB at 32). Its RSS sum (up to 2.4 GB)
     counts shared buffers once per backend, so it is not real memory use.
7. **Variance across repeats is moderate at 1–16 clients.** The throughput spread (min–max) stays within
   about 7% (largest: PostgreSQL at 16 clients, 10.05–10.75 wf/s), and the end-to-end p95 spread within
   about 9%. It is larger at 32 clients and in the worker-recovery case above. The host
   is a shared VM, so other tenants may add noise that cannot be controlled.

## Not measured / limitations (documented, not hidden)

- **Multi-host:** not measured. The replica, workers, database and load generator share one 2-CPU host.
- **Load generator on the same host:** it consumes 2.5–13% of the host, which is reported per level.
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
- **CPU sampling:** CPU sampling slows down when the host is saturated: 55–60 samples instead of 80 in the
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
