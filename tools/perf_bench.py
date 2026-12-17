#!/usr/bin/env python3
"""UAO-P10-102: reproducible single-host performance benchmark of the distributed runtime.

What runs (all on ONE host, real OS processes, real HTTP, real database):

* one control-plane replica (``uao server``) and ``--workers`` worker processes (``uao worker``),
  started by the test harness ``tests/distributed/harness.py`` (reused, not duplicated);
* a closed-loop load generator in this process: ``c`` client threads, each submits a workflow
  (a chain of ``--steps`` ``uao.builtin.uppercase`` tasks: no model, no external service), then polls
  ``GET /v1/workflows/{id}`` every ``--poll`` seconds until it is terminal, then submits the next;
* graduated load: every concurrency level in ``--levels`` gets a warm-up phase (discarded) and a
  measurement phase; the whole sequence is repeated ``--repeats`` times on a fresh database;
* recovery: SIGKILL of the replica and, separately, of one worker under load, followed by an
  immediate restart of the same process (same port / same credential), timed until readiness and
  until service is restored.

Measured, never estimated:

* latency p50/p95/p99 of ``POST /v1/workflows`` and of the poll request (client side), of the
  workflow end to end (client observed and server timestamps), of the server-side stages (see
  ``_server_side``) and the orchestration time = server end-to-end minus the time spent on the
  worker side (claim -> report received, an upper bound of task execution). NFR-PERF asks for
  orchestration separate from model time; this workload has no model, so the worker side is the
  whole non-orchestration part;
* throughput: workflows/s, tasks/s and HTTP requests/s completed inside the measurement window;
* CPU-seconds and utilisation, mean and peak RSS, per role (replica, workers, postgres, client),
  sampled from ``/proc``;
* recovery times (see ``_recover_replica`` / ``_recover_worker``).

Single host only: the numbers say nothing about multi-host deployments. The runtime runs with its
default timing settings (``RuntimeConfig.from_env`` defaults), not the shortened test settings.

Usage::

    python tools/perf_bench.py --stores sqlite,postgresql --out TEST_EVIDENCE/p10-102/raw
    # PostgreSQL needs UAO_TEST_PG_URL (an admin URL; one fresh database per repeat is created)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import signal
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "distributed"))
sys.path.insert(0, str(ROOT / "src"))

SCHEMA = "uao-perf-bench/1"

# Runtime timing defaults of RuntimeConfig.from_env / SqlStore. The harness applies shortened test
# values (FAST_ENV); the benchmark overrides them back so the measured system is the default one.
DEFAULT_RUNTIME_ENV = {
    "UAO_LEASE_TTL": "10.0",
    "UAO_PARTITION_TTL": "5.0",
    "UAO_NODE_TTL": "15.0",
    "UAO_TICK_INTERVAL": "0.2",
    "UAO_PARTITIONS": "16",
    "UAO_RETRY_BASE": "0.5",
    "UAO_RETRY_CAP": "30.0",
    "UAO_PG_IDLE_TX_TIMEOUT_MS": "10000",
    "UAO_PG_LOCK_TIMEOUT_MS": "5000",
    "UAO_LOG_LEVEL": "WARNING",
    "UAO_TEST_LOG_LEVEL": "WARNING",
}

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELED", "COMPENSATED"}
LATENCY_KEYS = ("submit", "poll", "workflow_e2e_client", "workflow_e2e_server", "orchestration", "worker_side_sum",
                "submit_to_first_enqueue", "task_dispatch_wait", "task_apply_wait")


# ---------------------------------------------------------------------------------------- statistics
def percentile(values: Iterable[float], q: float) -> float | None:
    """Linear-interpolated percentile (the 'linear' / type-7 definition); ``None`` for no data."""
    xs = sorted(values)
    if not xs:
        return None
    if not 0 <= q <= 100:
        raise ValueError("q must be within [0, 100]")
    pos = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def summarize(values: Iterable[float]) -> dict[str, Any]:
    xs = [float(v) for v in values]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "min": min(xs), "mean": statistics.fmean(xs), "p50": percentile(xs, 50),
            "p95": percentile(xs, 95), "p99": percentile(xs, 99), "max": max(xs)}


# ---------------------------------------------------------------------------------------- /proc sampling
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_KB = (os.sysconf("SC_PAGE_SIZE") // 1024) if hasattr(os, "sysconf") else 4


def proc_stat(pid: int) -> dict[str, float] | None:
    """utime/stime/cutime/cstime in seconds, ppid and RSS (kB) of one process; ``None`` if gone."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        statm = Path(f"/proc/{pid}/statm").read_text().split()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    rest = raw[raw.rindex(")") + 2:].split()      # fields after "pid (comm)"; rest[0] is field 3
    return {"ppid": int(rest[1]), "utime": int(rest[11]) / CLK_TCK, "stime": int(rest[12]) / CLK_TCK,
            "cutime": int(rest[13]) / CLK_TCK, "cstime": int(rest[14]) / CLK_TCK,
            "rss_kb": int(statm[1]) * PAGE_KB}


def proc_pss_kb(pid: int) -> int | None:
    """Proportional set size (shared pages divided among sharers); ``None`` if unavailable."""
    try:
        for ln in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if ln.startswith("Pss:"):
                return int(ln.split()[1])
    except (OSError, ValueError):
        return None
    return None


def _children_map() -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            st = proc_stat(int(entry))
            if st:
                out.setdefault(int(st["ppid"]), []).append(int(entry))
    return out


def tree_usage(root: int, children: dict[int, list[int]], *, include_reaped: bool = True,
               tree: bool = True) -> dict[str, float] | None:
    """CPU seconds and RSS of a process tree.

    CPU = own utime+stime of every live process in the tree + the root's cutime/cstime (children it
    already reaped, e.g. finished PostgreSQL backends). RSS = sum over live processes (shared pages
    are counted once per process, so the sum is an upper bound); PSS = sum of proportional sizes
    (shared pages split among the processes sharing them). ``tree=False`` measures the root only.
    """
    top = proc_stat(root)
    if top is None:
        return None
    cpu = top["utime"] + top["stime"] + ((top["cutime"] + top["cstime"]) if include_reaped else 0.0)
    rss = top["rss_kb"]
    pss = proc_pss_kb(root) or 0
    stack = list(children.get(root, [])) if tree else []
    n = 1
    while stack:
        pid = stack.pop()
        st = proc_stat(pid)
        if st is None:
            continue
        n += 1
        cpu += st["utime"] + st["stime"]
        rss += st["rss_kb"]
        pss += proc_pss_kb(pid) or 0
        stack.extend(children.get(pid, []))
    return {"cpu_s": cpu, "rss_kb": rss, "pss_kb": pss, "processes": n}


class ResourceSampler(threading.Thread):
    """Samples CPU and RSS of named process trees every ``interval`` seconds."""

    def __init__(self, roles: Callable[[], dict[str, list[tuple[int, bool, bool]]]], interval: float = 0.25) -> None:
        super().__init__(daemon=True)
        self.roles = roles            # role -> [(pid, include_reaped_children, whole_tree)]; re-read per sample
        self.interval = interval
        self.samples: list[dict[str, Any]] = []
        self._halt = threading.Event()   # not "_stop": that name is a threading.Thread method on Python 3.12

    def sample_once(self) -> dict[str, Any]:
        children = _children_map()
        row: dict[str, Any] = {"t": time.monotonic()}
        for role, pids in self.roles().items():
            cpu = rss = pss = 0.0
            seen = 0
            for pid, reaped, whole in pids:
                u = tree_usage(pid, children, include_reaped=reaped, tree=whole)
                if u:
                    cpu += u["cpu_s"]
                    rss += u["rss_kb"]
                    pss += u["pss_kb"]
                    seen += 1
            row[role] = {"cpu_s": cpu, "rss_kb": rss, "pss_kb": pss, "roots": seen}
        return row

    def run(self) -> None:
        while not self._halt.is_set():
            self.samples.append(self.sample_once())
            self._halt.wait(self.interval)

    def stop(self) -> None:
        self._halt.set()
        self.join(5)

    def window(self, t0: float, t1: float, ncpu: int) -> dict[str, Any]:
        """CPU-seconds, utilisation and RSS per role over [t0, t1] (monotonic clock)."""
        rows = [s for s in self.samples if t0 <= s["t"] <= t1]
        if len(rows) < 2:
            return {"error": "fewer than 2 samples in window"}
        wall = rows[-1]["t"] - rows[0]["t"]
        out: dict[str, Any] = {"samples": len(rows), "wall_s": wall}
        for role in rows[0]:
            if role == "t":
                continue
            series = [r[role] for r in rows if role in r]
            # CPU is cumulative per process; a process restarted in the window would reset it, so only
            # positive steps are summed.
            cpu = sum(max(0.0, b["cpu_s"] - a["cpu_s"]) for a, b in zip(series, series[1:]))
            rss = [r["rss_kb"] / 1024.0 for r in series if r["roots"]]
            pss = [r["pss_kb"] / 1024.0 for r in series if r["roots"] and r["pss_kb"]]
            out[role] = {"cpu_seconds": cpu, "cpu_pct_of_one_core": 100.0 * cpu / wall if wall else None,
                         "cpu_pct_of_host": 100.0 * cpu / wall / ncpu if wall else None,
                         "rss_mb_mean": statistics.fmean(rss) if rss else None,
                         "rss_mb_max": max(rss) if rss else None,
                         "pss_mb_mean": statistics.fmean(pss) if pss else None,
                         "pss_mb_max": max(pss) if pss else None}
        return out


# ---------------------------------------------------------------------------------------- environment
def _read(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def environment(store_versions: dict[str, str]) -> dict[str, Any]:
    cpu_model = next((ln.split(":", 1)[1].strip() for ln in _read("/proc/cpuinfo").splitlines()
                      if ln.startswith("model name")), platform.processor())
    mem_kb = next((int(ln.split()[1]) for ln in _read("/proc/meminfo").splitlines() if ln.startswith("MemTotal")), 0)
    osr = dict(ln.split("=", 1) for ln in _read("/etc/os-release").splitlines() if "=" in ln)
    def git(*a: str) -> str:
        try:
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:  # noqa: BLE001
            return ""
    version = next((ln.split("=", 1)[1].strip().strip('"') for ln in _read(str(ROOT / "pyproject.toml")).splitlines()
                    if ln.startswith("version")), "")
    try:
        import psycopg  # type: ignore
        psycopg_version = psycopg.__version__
    except ImportError:
        psycopg_version = None
    return {
        "scope": "single-host",
        "cpu_model": cpu_model, "logical_cpus": os.cpu_count(),
        "cpu_affinity": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "memory_total_mb": round(mem_kb / 1024), "os": osr.get("PRETTY_NAME", "").strip('"'),
        "kernel": platform.release(), "machine": platform.machine(),
        "virtualised": Path("/proc/sys/kernel/osrelease").exists() and "hypervisor" in _read("/proc/cpuinfo"),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "psycopg": psycopg_version,
        "stores": store_versions,
        "project_version": version, "git_sha": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "clk_tck": CLK_TCK,
        # the exact code that produced the numbers (the tool may be uncommitted while it is developed)
        "code_sha256": {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest()
                        for f in (Path(__file__).resolve(), ROOT / "tests" / "distributed" / "harness.py")},
        "load_average_at_start": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
    }


# ---------------------------------------------------------------------------------------- load
@dataclass
class WfRecord:
    phase: str
    t_submit: float
    t_ack: float | None = None
    t_done: float | None = None
    status: str | None = None
    workflow_id: str | None = None
    error: str | None = None


@dataclass
class ReqRecord:
    kind: str
    t0: float
    t1: float
    status: int


@dataclass
class LoadState:
    phase: str = "idle"
    stop_at: float = 0.0
    wfs: list[WfRecord] = field(default_factory=list)
    reqs: list[ReqRecord] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _steps(n: int) -> list[dict[str, Any]]:
    out = []
    for i in range(n):
        out.append({"id": f"s{i}", "capability": "uao.builtin.uppercase", "operation": "transform",
                    "input": {"text": f"bench {i}"}, "depends_on": [f"s{i-1}"] if i else []})
    return out


def _client(urls: Callable[[], list[str]], token: str, state: LoadState, *, steps: int, poll: float,
            wf_timeout: float, deadline: Callable[[], float]) -> None:
    import requests

    sess = requests.Session()
    sess.headers["Authorization"] = f"Bearer {token}"
    body = {"goal": "perf bench", "tenant_id": "bench", "steps": _steps(steps)}

    def call(kind: str, method: str, path: str, **kw: Any) -> Any:
        t0 = time.monotonic()
        status = 0
        try:
            r = sess.request(method, urls()[0] + path, timeout=10, **kw)
            status = r.status_code
            return r
        except requests.RequestException:
            return None
        finally:
            with state.lock:
                state.reqs.append(ReqRecord(kind, t0, time.monotonic(), status))

    while time.monotonic() < deadline():
        rec = WfRecord(state.phase, time.monotonic())
        r = call("submit", "POST", "/v1/workflows", json=body)
        if r is None or r.status_code != 200:
            rec.error = f"submit {getattr(r, 'status_code', 'unreachable')}"
            rec.t_done = time.monotonic()
            with state.lock:
                state.wfs.append(rec)
            time.sleep(0.1)
            continue
        rec.t_ack = time.monotonic()
        rec.workflow_id = r.json()["workflow_id"]
        end = rec.t_ack + wf_timeout
        while time.monotonic() < end:
            time.sleep(poll)
            g = call("poll", "GET", f"/v1/workflows/{rec.workflow_id}")
            if g is not None and g.status_code == 200 and g.json().get("status") in TERMINAL:
                rec.status = g.json()["status"]
                break
        rec.t_done = time.monotonic()
        if rec.status is None:
            rec.error = "timeout"
        with state.lock:
            state.wfs.append(rec)


def run_load(urls: Callable[[], list[str]], token: str, *, concurrency: int, until: Callable[[], float],
             state: LoadState, steps: int, poll: float, wf_timeout: float) -> list[threading.Thread]:
    threads = [threading.Thread(target=_client, args=(urls, token, state), daemon=True,
                                kwargs={"steps": steps, "poll": poll, "wf_timeout": wf_timeout, "deadline": until})
               for _ in range(concurrency)]
    for t in threads:
        t.start()
    return threads


# ---------------------------------------------------------------------------------------- one stack
class Stack:
    """One replica + N workers over a fresh store, via the reused test harness."""

    def __init__(self, store_kind: str, workdir: Path, *, workers: int, slots: int) -> None:
        from harness import Cluster, new_store_url

        workdir.mkdir(parents=True, exist_ok=True)
        self.store_kind = store_kind
        self.store_url = new_store_url(store_kind, workdir)
        self.cluster = Cluster(self.store_url, workdir, env=dict(DEFAULT_RUNTIME_ENV))
        self.url = self.cluster.start_replica("r0")
        self.api = self.cluster.api()
        self.api.post("/v1/admin/tenants", {"tenant_id": "bench", "name": "Benchmark"})
        self.names = [f"w{i}" for i in range(workers)]
        for name in self.names:
            self.cluster.start_worker(name, slots=slots)
        self.wait_workers()
        self.token = self.cluster.token_file.read_text().strip()

    def wait_workers(self, timeout: float = 60) -> None:
        from harness import wait_until

        wait_until(lambda: sum(n["status"] == "ACTIVE" and n["name"] in self.names
                               for n in self.api.get("/v1/nodes")) == len(self.names), timeout, msg="workers active")

    def urls(self) -> list[str]:
        return [self.url]

    def replica_proc(self):
        return self.cluster.replicas[0][0]

    def restart_replica(self) -> None:
        """Start the same replica (same id, port, store) again after it died."""
        from harness import Proc

        old = self.replica_proc()
        new = Proc(old.args, old.log_path, old.env).start()
        self.cluster.replicas[0] = (new, self.url)

    def roles(self) -> dict[str, list[tuple[int, bool, bool]]]:
        # the load generator is the parent of the replica and the workers: measure its own process only
        out: dict[str, list[tuple[int, bool, bool]]] = {"client": [(os.getpid(), False, False)]}
        rp = self.replica_proc()
        out["replica"] = [(rp.proc.pid, True, True)] if rp.alive else []
        out["workers"] = [(p.proc.pid, True, True) for p in self.cluster.workers.values() if p.alive]
        pg = postgres_pid()
        if self.store_kind == "postgresql" and pg:
            out["postgres"] = [(pg, True, True)]
        return out

    def close(self) -> None:
        self.cluster.close()


def postgres_pid() -> int | None:
    """PID of a local postmaster, if the bench host runs it (``UAO_BENCH_PG_PID`` or its pid file)."""
    if os.environ.get("UAO_BENCH_PG_PID"):
        return int(os.environ["UAO_BENCH_PG_PID"])
    pidfile = os.environ.get("UAO_BENCH_PG_PIDFILE")
    if pidfile and Path(pidfile).exists():
        return int(Path(pidfile).read_text().split()[0])
    return None


def store_version(kind: str) -> str:
    if kind == "sqlite":
        return f"SQLite {sqlite3.sqlite_version} (file, WAL)"
    from harness import pg_admin_url
    import psycopg  # type: ignore

    with psycopg.connect(pg_admin_url()) as conn:
        return conn.execute("SELECT version()").fetchone()[0]


# ---------------------------------------------------------------------------------------- phases
def _window_metrics(state: LoadState, t0: float, t1: float, steps: int) -> dict[str, Any]:
    # steady-state window: every workflow whose completion was observed inside [t0, t1] counts, whatever
    # its submit time (the load is already running before t0). Counting only "submitted and completed in
    # the window" would undercount by ~e2e/duration under heavy load.
    wfs = [w for w in state.wfs if w.t_done is not None and t0 <= w.t_done <= t1]
    ok = [w for w in wfs if w.status == "SUCCEEDED"]
    reqs = [r for r in state.reqs if t0 <= r.t1 <= t1]
    wall = t1 - t0
    return {
        "window_s": wall,
        "workflows": {"completed": len(wfs), "succeeded": len(ok),
                      "failed_or_error": len(wfs) - len(ok),
                      "errors": sorted({w.error or w.status for w in wfs if w.status != "SUCCEEDED"}),
                      "per_s": len(ok) / wall},
        "tasks_per_s": len(ok) * steps / wall,
        "requests": {"completed": len(reqs), "per_s": len(reqs) / wall,
                     "non_2xx": sum(not 200 <= r.status < 300 for r in reqs)},
        "latency_ms": {
            "submit": summarize(1000 * (r.t1 - r.t0) for r in reqs if r.kind == "submit"),
            "poll": summarize(1000 * (r.t1 - r.t0) for r in reqs if r.kind == "poll"),
            "workflow_e2e_client": summarize(1000 * (w.t_done - w.t_submit) for w in ok),
        },
        "_ok_ids": [w.workflow_id for w in ok],
    }


def _server_side(store_url: str, ids: list[str]) -> dict[str, Any]:
    """Stage timings of measured workflows from the store's own timestamps.

    Read directly from the database after the window (not part of the load). ``started_at`` of a task
    is only written when its result is applied (unless the task checkpoints), so task rows cannot
    separate execution time; the dispatch and report rows can:

    * ``dispatch_wait``  enqueued_at -> claimed_at       (queue + worker claim polling)
    * ``worker_side``    claimed_at -> report received   (task execution + report HTTP round trip;
                                                          an upper bound of execution time)
    * ``apply_wait``     report received -> applied_at   (coordinator tick)
    * ``orchestration``  workflow end-to-end minus the sum of ``worker_side`` of its tasks
    """
    from uao.store import SqlStore

    e2e, worker, orch, first = [], [], [], []
    dwait, apply_ = [], []
    store = SqlStore(store_url)
    try:
        for chunk in (ids[i:i + 200] for i in range(0, len(ids), 200)):
            marks = ",".join("?" * len(chunk))
            wfs = {w["workflow_id"]: w for w in store.query(
                f"SELECT workflow_id, created_at, finished_at FROM uao_workflows WHERE workflow_id IN ({marks})", chunk)}
            rows = store.query(
                "SELECT t.workflow_id AS wf, d.enqueued_at AS enq, d.claimed_at AS clm, r.received_at AS rcv,"
                " r.applied_at AS app FROM uao_tasks t JOIN uao_dispatch d ON d.task_id=t.task_id AND d.state='DONE'"
                " JOIN uao_reports r ON r.dispatch_id=d.dispatch_id AND r.kind<>'checkpoint'"
                f" WHERE t.workflow_id IN ({marks})", chunk)
            per: dict[str, list[dict]] = {}
            for r in rows:
                per.setdefault(r["wf"], []).append(r)
            for wf_id, w in wfs.items():
                rs = per.get(wf_id, [])
                if not w["finished_at"] or not rs:
                    continue
                total = w["finished_at"] - w["created_at"]
                ws = sum(r["rcv"] - r["clm"] for r in rs)
                e2e.append(1000 * total)
                worker.append(1000 * ws)
                orch.append(1000 * (total - ws))
                first.append(1000 * (min(r["enq"] for r in rs) - w["created_at"]))
                dwait.extend(1000 * (r["clm"] - r["enq"]) for r in rs)
                apply_.extend(1000 * (r["app"] - r["rcv"]) for r in rs if r["app"])
    finally:
        store.close()
    return {"workflow_e2e_server": summarize(e2e), "worker_side_sum": summarize(worker),
            "orchestration": summarize(orch), "submit_to_first_enqueue": summarize(first),
            "task_dispatch_wait": summarize(dwait), "task_apply_wait": summarize(apply_)}


def run_levels(stack: Stack, args: argparse.Namespace, ncpu: int, log: Callable[[str], None]) -> list[dict[str, Any]]:
    results = []
    for level in args.levels:
        state = LoadState()
        sampler = ResourceSampler(stack.roles, args.sample_interval)
        sampler.start()
        t_warm = time.monotonic()
        t0 = t_warm + args.warmup
        t1 = t0 + args.duration
        state.phase = "warmup"
        threads = run_load(stack.urls, stack.token, concurrency=level, until=lambda: t1, state=state,
                           steps=args.steps, poll=args.poll, wf_timeout=args.wf_timeout)
        time.sleep(max(0.0, t0 - time.monotonic()))
        if args.warmup_min_workflows:
            # a cold or loaded host may not finish any workflow inside a short fixed warm-up; extend it (bounded
            # by --wf-timeout) until enough have completed, so the window never starts on a cold system
            limit = t_warm + args.warmup + args.wf_timeout
            while (sum(1 for w in list(state.wfs) if w.t_done) < args.warmup_min_workflows
                   and time.monotonic() < limit):
                time.sleep(0.05)
            t0 = max(t0, time.monotonic())
            t1 = t0 + args.duration  # run_load's `until` reads t1 at call time
        warm_done = sum(1 for w in list(state.wfs) if w.t_done)
        warm_met = warm_done >= args.warmup_min_workflows
        if not warm_met:
            print(f"warning: warm-up minimum not met ({warm_done} < {args.warmup_min_workflows} workflows "
                  f"completed before the --wf-timeout bound); the window starts anyway", file=sys.stderr)
        state.phase = "measure"
        time.sleep(max(0.0, t1 - time.monotonic()))
        for t in threads:
            t.join(args.wf_timeout + 15)
        sampler.stop()
        m = _window_metrics(state, t0, t1, args.steps)
        m["latency_ms"].update(_server_side(stack.store_url, m.pop("_ok_ids")))
        m["resources"] = sampler.window(t0, t1, ncpu)
        m["concurrency"] = level
        m["warmup"] = {"seconds": args.warmup, "seconds_actual": round(t0 - t_warm, 3),
                       "min_workflows": args.warmup_min_workflows, "min_workflows_met": warm_met,
                       "completed_at_window_start": warm_done,
                       "workflows_discarded": sum((w.t_done or 0) < t0 for w in state.wfs)}
        m["drained_after_window"] = sum((w.t_done or 0) > t1 for w in state.wfs)
        m["window_rule"] = "workflows and requests completed inside [t0, t1]"
        results.append(m)
        log(f"  c={level}: {m['workflows']['per_s']:.2f} wf/s, submit p95 "
            f"{m['latency_ms']['submit'].get('p95', float('nan')):.1f} ms, e2e p95 "
            f"{m['latency_ms']['workflow_e2e_server'].get('p95', float('nan')):.0f} ms, errors "
            f"{m['workflows']['failed_or_error']}")
    return results


def _poll_until(fn: Callable[[], bool], timeout: float, interval: float = 0.02) -> float | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if fn():
                return time.monotonic()
        except Exception:  # noqa: BLE001 - the service is down on purpose
            pass
        time.sleep(interval)
    return None


def _probe_success(stack: Stack, timeout: float) -> float | None:
    """Time at which a workflow submitted now has SUCCEEDED (submission retried while refused)."""
    import requests

    h = {"Authorization": f"Bearer {stack.token}"}
    body = {"goal": "recovery probe", "tenant_id": "bench", "steps": _steps(1)}
    end = time.monotonic() + timeout
    wf_id = None
    while time.monotonic() < end and wf_id is None:
        try:
            r = requests.post(stack.url + "/v1/workflows", json=body, headers=h, timeout=5)
            if r.status_code == 200:
                wf_id = r.json()["workflow_id"]
                break
        except requests.RequestException:
            pass
        time.sleep(0.05)
    if wf_id is None:
        return None
    def done() -> bool:
        return requests.get(f"{stack.url}/v1/workflows/{wf_id}", headers=h, timeout=5).json()["status"] == "SUCCEEDED"
    return _poll_until(done, max(0.0, end - time.monotonic()), 0.02)


def _inflight(stack: Stack) -> list[str]:
    return [w["workflow_id"] for w in stack.api.get("/v1/workflows?limit=1000")
            if w["status"] not in TERMINAL]


def _recover_replica(stack: Stack, args: argparse.Namespace) -> dict[str, Any]:
    import requests

    state = LoadState(phase="recovery")
    stop = [time.monotonic() + 3600]
    threads = run_load(stack.urls, stack.token, concurrency=1, until=lambda: stop[0], state=state,
                       steps=args.steps, poll=args.poll, wf_timeout=args.wf_timeout)
    time.sleep(2.0)
    before = set(_inflight(stack))
    proc = stack.replica_proc()
    t_kill = time.monotonic()
    proc.proc.send_signal(signal.SIGKILL)
    proc.proc.wait(10)
    t_dead = time.monotonic()
    stack.restart_replica()
    t_spawn = time.monotonic()
    t_health = _poll_until(lambda: requests.get(stack.url + "/v1/health", timeout=1).ok, args.recovery_timeout)
    def ready() -> bool:
        r = requests.get(stack.url + "/v1/ready", timeout=1)
        b = r.json()
        return r.status_code == 200 and b.get("ready") and len(b.get("owned_partitions", [])) == int(
            DEFAULT_RUNTIME_ENV["UAO_PARTITIONS"])
    t_ready = _poll_until(ready, args.recovery_timeout)
    t_service = _probe_success(stack, args.recovery_timeout)
    # in-flight work at the kill must finish without loss
    def all_done() -> bool:
        return all(stack.api.get(f"/v1/workflows/{i}")["status"] in TERMINAL for i in before)
    t_inflight = _poll_until(all_done, args.recovery_timeout, 0.2)
    lost = [i for i in before if stack.api.get(f"/v1/workflows/{i}")["status"] != "SUCCEEDED"]
    stop[0] = 0
    for t in threads:
        t.join(args.wf_timeout + 15)
    rel = lambda t: None if t is None else round(t - t_kill, 4)  # noqa: E731
    return {"scenario": "replica SIGKILL + immediate restart (same id, port, store)",
            "kill_to_process_reaped_s": rel(t_dead), "kill_to_restart_issued_s": rel(t_spawn),
            "kill_to_health_s": rel(t_health), "kill_to_ready_all_partitions_s": rel(t_ready),
            "kill_to_new_workflow_succeeded_s": rel(t_service),
            "inflight_at_kill": len(before), "kill_to_inflight_terminal_s": rel(t_inflight),
            "inflight_not_succeeded": lost,
            "client_errors_during_recovery": sum(1 for w in state.wfs if w.error)}


def _recover_worker(stack: Stack, args: argparse.Namespace) -> dict[str, Any]:
    state = LoadState(phase="recovery")
    stop = [time.monotonic() + 3600]
    threads = run_load(stack.urls, stack.token, concurrency=max(2, len(stack.names)), until=lambda: stop[0],
                       state=state, steps=args.steps, poll=args.poll, wf_timeout=args.wf_timeout)
    time.sleep(2.0)
    name = stack.names[0]
    node_id = stack.cluster.node_id(name)
    proc = stack.cluster.workers[name]
    before = set(_inflight(stack))
    seen_before = len(stack.api.get(f"/v1/nodes/{node_id}/history"))
    t_kill = time.monotonic()
    wall_kill = time.time()
    proc.proc.send_signal(signal.SIGKILL)
    proc.proc.wait(10)
    from harness import Proc

    wall_spawn = time.time()
    stack.cluster.workers[name] = Proc(proc.args, proc.log_path, proc.env).start()  # same credential file
    t_spawn = time.monotonic()
    def registered() -> bool:
        # Only the NEW process can produce a "re-registered" node event. last_heartbeat is not usable:
        # a claim/heartbeat request the killed process sent just before SIGKILL can still be committed by
        # the server after the kill and move last_heartbeat past the restart time.
        hist = stack.api.get(f"/v1/nodes/{node_id}/history")[seen_before:]
        if not any(e["type"] == "re-registered" and float(e["at"]) >= wall_spawn for e in hist):
            return False
        n = next(n for n in stack.api.get("/v1/nodes") if n["node_id"] == node_id)
        return n["status"] == "ACTIVE"
    t_active = _poll_until(registered, args.recovery_timeout, 0.05)
    t_service = _probe_success(stack, args.recovery_timeout)   # any worker may serve the probe
    from uao.store import SqlStore

    store = SqlStore(stack.store_url)
    node_task_closed: list[float] = []
    try:
        # the restarted process itself serves again: first dispatch it claimed after the restart and
        # finished. Taken from the store's closed_at timestamp (wall clock), so the poll interval does
        # not add to the measured value.
        def node_done() -> bool:
            v = store.scalar("SELECT MIN(closed_at) FROM uao_dispatch WHERE node_id=? AND state='DONE'"
                             " AND claimed_at>=?", (node_id, wall_spawn))
            if v is None:
                return False
            node_task_closed.append(float(v))
            return True
        _poll_until(node_done, args.recovery_timeout, 0.1)
    finally:
        store.close()
    t_node_task = (t_kill + (node_task_closed[0] - wall_kill)) if node_task_closed else None
    def all_done() -> bool:
        return all(stack.api.get(f"/v1/workflows/{i}")["status"] in TERMINAL for i in before)
    t_inflight = _poll_until(all_done, args.recovery_timeout, 0.2)
    lost = [i for i in before if stack.api.get(f"/v1/workflows/{i}")["status"] != "SUCCEEDED"]
    stop[0] = 0
    for t in threads:
        t.join(args.wf_timeout + 15)
    rel = lambda t: None if t is None else round(t - t_kill, 4)  # noqa: E731
    return {"scenario": f"worker {name} SIGKILL + immediate restart (same credential); other workers keep running",
            "kill_to_restart_issued_s": rel(t_spawn), "kill_to_node_reregistered_s": rel(t_active),
            "kill_to_restarted_node_completed_task_s": rel(t_node_task),
            "kill_to_new_workflow_succeeded_s": rel(t_service),
            "inflight_at_kill": len(before), "kill_to_inflight_terminal_s": rel(t_inflight),
            "inflight_not_succeeded": lost,
            "client_errors_during_recovery": sum(1 for w in state.wfs if w.error)}


# ---------------------------------------------------------------------------------------- aggregate
def aggregate(repeats: list[dict[str, Any]]) -> dict[str, Any]:
    """Across repeats: median and range of each per-repeat value (no pooling of raw samples)."""
    def spread(vals: list[float]) -> dict[str, Any]:
        vals = [v for v in vals if v is not None]
        if not vals:
            return {"n": 0}
        return {"n": len(vals), "median": statistics.median(vals), "min": min(vals), "max": max(vals)}

    levels: dict[int, dict[str, Any]] = {}
    for rep in repeats:
        for m in rep["levels"]:
            levels.setdefault(m["concurrency"], []).append(m)
    out_levels = []
    for c, ms in sorted(levels.items()):
        row: dict[str, Any] = {"concurrency": c, "repeats": len(ms),
                               "workflows_per_s": spread([m["workflows"]["per_s"] for m in ms]),
                               "tasks_per_s": spread([m["tasks_per_s"] for m in ms]),
                               "requests_per_s": spread([m["requests"]["per_s"] for m in ms]),
                               "errors": sum(m["workflows"]["failed_or_error"] for m in ms),
                               "non_2xx": sum(m["requests"]["non_2xx"] for m in ms)}
        for key in LATENCY_KEYS:
            row[key] = {q: spread([m["latency_ms"][key].get(q) for m in ms]) for q in ("p50", "p95", "p99")}
        roles = sorted({r for m in ms for r, v in m["resources"].items() if isinstance(v, dict)})
        row["resources"] = {r: {k: spread([m["resources"].get(r, {}).get(k) for m in ms])
                                for k in ("cpu_seconds", "cpu_pct_of_host", "rss_mb_mean", "rss_mb_max",
                                          "pss_mb_mean", "pss_mb_max")}
                            for r in roles}
        out_levels.append(row)
    rec: dict[str, Any] = {}
    for kind in ("replica", "worker"):
        runs = [r for rep in repeats for r in rep["recovery"].get(kind, [])]
        if runs:
            keys = [k for k, v in runs[0].items() if k.endswith("_s")]
            rec[kind] = {k: spread([r[k] for r in runs]) for k in keys}
            rec[kind]["runs"] = len(runs)
            rec[kind]["inflight_not_succeeded"] = sum(len(r["inflight_not_succeeded"]) for r in runs)
            rec[kind]["incomplete_runs"] = sum(any(r[k] is None for k in keys) for r in runs)
    return {"levels": out_levels, "recovery": rec}


# ---------------------------------------------------------------------------------------- report
def _f(v: Any, nd: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{v:.{nd}f}"


def _med(d: dict[str, Any], nd: int = 1) -> str:
    if not d or not d.get("n"):
        return "n/a"
    return f"{_f(d['median'], nd)} [{_f(d['min'], nd)}–{_f(d['max'], nd)}]"


def render_report(result: dict[str, Any]) -> str:
    env = result["environment"]
    cfg = result["config"]
    lines = [f"# P10-102 benchmark — generated report ({result['schema']})", "",
             "Generated by `tools/perf_bench.py` from the raw JSON next to this file. Values are "
             "`median [min–max]` across repeats. **Single host only**; no multi-host claim.", "",
             "## Environment", "",
             f"- CPU: {env['cpu_model']}, {env['logical_cpus']} logical CPUs (affinity {env['cpu_affinity']}); "
             f"RAM {env['memory_total_mb']} MB; virtualised: {env['virtualised']}",
             f"- OS: {env['os']}, kernel {env['kernel']}; Python {env['python']}; SQLite {env['sqlite']}; "
             f"psycopg {env['psycopg']}",
             f"- Project {env['project_version']} at `{env['git_sha']}` (dirty working tree: {env['git_dirty']})"]
    for k, v in env["stores"].items():
        lines.append(f"- Store `{k}`: {v}")
    lines += ["", "## Configuration", "",
              f"- Topology: 1 replica + {cfg['workers']} workers × {cfg['slots']} slots, all on this host; "
              f"load generator in the same host ({cfg['levels']} closed-loop clients)",
              f"- Workflow: chain of {cfg['steps']} `uao.builtin.uppercase` tasks (no model, no external service); "
              f"poll every {cfg['poll']} s",
              f"- Warm-up {cfg['warmup']} s (discarded), measurement {cfg['duration']} s per level; "
              f"{cfg['repeats']} repeats, each on a fresh database; recovery {cfg['recovery_repeats']} runs per scenario",
              f"- Runtime env: `{json.dumps(cfg['runtime_env'], sort_keys=True)}`", ""]
    for store, agg in result["aggregate"].items():
        lines += [f"## {store}", "", "### Throughput", "",
                  "| clients | workflows/s | tasks/s | requests/s | failed workflows | non-2xx |", "|---|---|---|---|---|---|"]
        for row in agg["levels"]:
            lines.append(f"| {row['concurrency']} | {_med(row['workflows_per_s'], 2)} | {_med(row['tasks_per_s'], 2)} | "
                         f"{_med(row['requests_per_s'], 1)} | {row['errors']} | {row['non_2xx']} |")
        lines += ["", "### Latency (ms)", "",
                  "| clients | metric | p50 | p95 | p99 |", "|---|---|---|---|---|"]
        for row in agg["levels"]:
            for key in LATENCY_KEYS:
                lines.append(f"| {row['concurrency']} | {key} | {_med(row[key]['p50'])} | {_med(row[key]['p95'])} | "
                             f"{_med(row[key]['p99'])} |")
        lines += ["", "### CPU and memory during the measurement window", "",
                  "| clients | role | CPU-seconds | CPU % of host | RSS mean MB | RSS max MB | PSS mean MB | PSS max MB |",
                  "|---|---|---|---|---|---|---|---|"]
        for row in agg["levels"]:
            for role, v in row["resources"].items():
                lines.append(f"| {row['concurrency']} | {role} | {_med(v['cpu_seconds'], 2)} | {_med(v['cpu_pct_of_host'])} | "
                             f"{_med(v['rss_mb_mean'])} | {_med(v['rss_mb_max'])} | {_med(v['pss_mb_mean'])} | "
                             f"{_med(v['pss_mb_max'])} |")
        lines += ["", "### Recovery (seconds after SIGKILL)", ""]
        for kind, rec in agg["recovery"].items():
            lines.append(f"- **{kind}** ({rec['runs']} runs; in-flight workflows not succeeded: "
                         f"{rec['inflight_not_succeeded']}; runs with a missing measurement: {rec['incomplete_runs']})")
            for k, v in rec.items():
                if isinstance(v, dict):
                    lines.append(f"  - `{k}`: {_med(v, 2)}")
        lines.append("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------- main
def run(args: argparse.Namespace, log: Callable[[str], None] = print) -> dict[str, Any]:
    from harness import drop_test_databases

    ncpu = os.cpu_count() or 1
    versions = {k: store_version(k) for k in args.stores}
    result: dict[str, Any] = {
        "schema": SCHEMA, "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "environment": environment(versions),
        "config": {"stores": args.stores, "levels": args.levels, "warmup": args.warmup, "duration": args.duration,
                   "repeats": args.repeats, "recovery_repeats": args.recovery_repeats, "workers": args.workers,
                   "slots": args.slots, "steps": args.steps, "poll": args.poll, "wf_timeout": args.wf_timeout,
                   "sample_interval": args.sample_interval, "runtime_env": DEFAULT_RUNTIME_ENV,
                   "percentile_method": "linear interpolation (type 7)"},
        "runs": {}, "aggregate": {}, "incomplete": [],
    }
    work = Path(args.workdir)
    try:
        for store in args.stores:
            reps = []
            for i in range(args.repeats):
                log(f"[{store}] repeat {i + 1}/{args.repeats}")
                stack = Stack(store, work / f"{store}-{i}-{uuid.uuid4().hex[:6]}", workers=args.workers, slots=args.slots)
                try:
                    rep = {"repeat": i + 1, "levels": run_levels(stack, args, ncpu, log),
                           "recovery": {"replica": [], "worker": []}}
                    if i < args.recovery_repeats:
                        for kind, fn in (("replica", _recover_replica), ("worker", _recover_worker)):
                            r = fn(stack, args)
                            rep["recovery"][kind].append(r)
                            log(f"  recovery {kind}: {json.dumps({k: v for k, v in r.items() if k.endswith('_s')})}")
                            if any(v is None for k, v in r.items() if k.endswith("_s")):
                                result["incomplete"].append(f"{store} repeat {i + 1} {kind} recovery: a step timed out")
                    reps.append(rep)
                finally:
                    stack.close()
            result["runs"][store] = reps
            result["aggregate"][store] = aggregate(reps)
    finally:
        drop_test_databases()
    result["finished_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return result


def _non_negative_int(v: str) -> int:
    n = int(v)
    if n < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {n}")
    return n

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--stores", default="sqlite", help="comma list: sqlite,postgresql")
    p.add_argument("--levels", default="1,4,8,16,32", help="closed-loop client counts (graduated load)")
    p.add_argument("--warmup", type=float, default=10.0)
    p.add_argument("--warmup-min-workflows", type=_non_negative_int, default=0,
                   help="extend the warm-up until this many workflows completed (bounded by --wf-timeout); 0 = off")
    p.add_argument("--duration", type=float, default=20.0)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--recovery-repeats", type=int, default=3)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--slots", type=int, default=4)
    p.add_argument("--steps", type=int, default=3)
    p.add_argument("--poll", type=float, default=0.05)
    p.add_argument("--wf-timeout", type=float, default=60.0)
    p.add_argument("--recovery-timeout", type=float, default=90.0)
    p.add_argument("--sample-interval", type=float, default=0.25)
    p.add_argument("--workdir", default="/tmp/uao-perf-bench")
    p.add_argument("--out", required=True, help="directory for result.json and report.md")
    a = p.parse_args(argv)
    a.stores = [s.strip() for s in a.stores.split(",") if s.strip()]
    a.levels = [int(x) for x in a.levels.split(",") if x.strip()]
    for s in a.stores:
        if s not in ("sqlite", "postgresql"):
            p.error(f"unknown store {s}")
    if a.recovery_repeats > a.repeats:
        p.error("--recovery-repeats cannot exceed --repeats")
    return a


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    result = run(args, log=lambda s: print(s, flush=True))
    (out / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    (out / "report.md").write_text(render_report(result))
    print(f"wrote {out / 'result.json'} and {out / 'report.md'}")
    return 1 if result["incomplete"] else 0


if __name__ == "__main__":
    sys.exit(main())
