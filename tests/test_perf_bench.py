"""Unit tests of tools/perf_bench.py (UAO-P10-102): statistics, /proc sampling, aggregation, report."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("perf_bench", ROOT / "tools" / "perf_bench.py")
pb = importlib.util.module_from_spec(spec)
sys.modules["perf_bench"] = pb
spec.loader.exec_module(pb)

linux = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs Linux /proc")


def test_percentile_linear_type7_known_values():
    xs = list(range(1, 101))                     # 1..100
    assert pb.percentile(xs, 50) == pytest.approx(50.5)
    assert pb.percentile(xs, 95) == pytest.approx(95.05)
    assert pb.percentile(xs, 99) == pytest.approx(99.01)
    assert pb.percentile([7.0], 99) == 7.0
    assert pb.percentile([], 50) is None
    assert pb.percentile([3, 1, 2], 0) == 1 and pb.percentile([3, 1, 2], 100) == 3
    with pytest.raises(ValueError):
        pb.percentile([1], 101)


def test_summarize_is_ordered_and_empty_is_explicit():
    s = pb.summarize([5, 1, 4, 2, 3])
    assert s["n"] == 5 and s["min"] == 1 and s["max"] == 5 and s["mean"] == 3
    assert s["min"] <= s["p50"] <= s["p95"] <= s["p99"] <= s["max"]
    assert pb.summarize([]) == {"n": 0}


@linux
def test_proc_sampling_sees_cpu_and_memory_of_a_busy_child():
    child = subprocess.Popen([sys.executable, "-c",
                              "import time\nb=bytearray(40*1024*1024)\nt=time.time()\nwhile time.time()-t<3: pass"])
    try:
        time.sleep(0.3)
        st = pb.proc_stat(child.pid)
        assert st is not None and st["ppid"] == os.getpid() and st["rss_kb"] > 30 * 1024
        sampler = pb.ResourceSampler(lambda: {"child": [(child.pid, True, True)],
                                              "me_only": [(os.getpid(), False, False)],
                                              "me_tree": [(os.getpid(), False, True)]}, interval=0.1)
        sampler.start()
        t0 = time.monotonic()
        time.sleep(1.2)
        t1 = time.monotonic()
        sampler.stop()
        w = sampler.window(t0, t1, os.cpu_count() or 1)
        assert w["samples"] >= 5
        # a busy loop uses most of one core; allow for a noisy shared host
        assert w["child"]["cpu_pct_of_one_core"] > 40
        assert w["child"]["rss_mb_max"] > 30 and w["child"]["pss_mb_max"] > 0
        # measuring the parent "own process only" must not include the busy child (no double counting)
        assert w["me_tree"]["cpu_seconds"] > w["me_only"]["cpu_seconds"] + 0.3
    finally:
        child.kill()
        child.wait()
    assert pb.proc_stat(child.pid) is None   # gone -> None, never a made-up value


def test_window_with_too_few_samples_reports_an_error_not_a_number():
    s = pb.ResourceSampler(lambda: {})
    s.samples = [{"t": 1.0}]
    assert "error" in s.window(0.0, 2.0, 2)


def test_window_ignores_cpu_reset_after_restart():
    s = pb.ResourceSampler(lambda: {})
    mk = lambda t, c: {"t": t, "r": {"cpu_s": c, "rss_kb": 1024, "pss_kb": 512, "roots": 1}}  # noqa: E731
    s.samples = [mk(0, 10), mk(1, 11), mk(2, 0.5), mk(3, 1.0)]   # restart between t=1 and t=2
    w = s.window(0, 3, 2)
    assert w["r"]["cpu_seconds"] == pytest.approx(1.5)
    assert w["r"]["cpu_pct_of_one_core"] == pytest.approx(50.0)
    assert w["r"]["cpu_pct_of_host"] == pytest.approx(25.0)
    assert w["r"]["rss_mb_mean"] == pytest.approx(1.0)


def _level(c, wfs, p95):
    lat = {k: {"n": 3, "p50": p95 / 2, "p95": p95, "p99": p95 * 1.1} for k in pb.LATENCY_KEYS}
    return {"concurrency": c, "workflows": {"per_s": wfs, "failed_or_error": 0}, "tasks_per_s": wfs * 3,
            "requests": {"per_s": wfs * 10, "non_2xx": 0}, "latency_ms": lat,
            "resources": {"replica": {"cpu_seconds": 1.0, "cpu_pct_of_host": 10.0, "rss_mb_mean": 80.0,
                                      "rss_mb_max": 81.0, "pss_mb_mean": 70.0, "pss_mb_max": 71.0}}}


def test_aggregate_median_and_range_and_recovery_incomplete_counted():
    rec_ok = {"kill_to_health_s": 0.5, "kill_to_ready_s": 5.0, "inflight_not_succeeded": []}
    rec_bad = {"kill_to_health_s": 0.6, "kill_to_ready_s": None, "inflight_not_succeeded": ["wf-x"]}
    reps = [{"levels": [_level(1, 1.0, 100), _level(4, 4.0, 200)], "recovery": {"replica": [rec_ok], "worker": []}},
            {"levels": [_level(1, 2.0, 300), _level(4, 3.0, 400)], "recovery": {"replica": [rec_bad], "worker": []}},
            {"levels": [_level(1, 1.5, 200), _level(4, 5.0, 300)], "recovery": {"replica": [], "worker": []}}]
    agg = pb.aggregate(reps)
    l1 = agg["levels"][0]
    assert l1["concurrency"] == 1 and l1["repeats"] == 3
    assert l1["workflows_per_s"] == {"n": 3, "median": 1.5, "min": 1.0, "max": 2.0}
    assert l1["submit"]["p95"]["median"] == 200
    r = agg["recovery"]["replica"]
    assert r["runs"] == 2 and r["incomplete_runs"] == 1 and r["inflight_not_succeeded"] == 1
    assert r["kill_to_ready_s"]["n"] == 1             # the missing value is not imputed
    assert "worker" not in agg["recovery"]


def test_render_report_contains_environment_and_all_sections():
    agg = pb.aggregate([{"levels": [_level(2, 2.0, 100)],
                         "recovery": {"replica": [{"kill_to_health_s": 0.5, "inflight_not_succeeded": []}],
                                      "worker": []}}])
    env = {k: "x" for k in ("cpu_model", "logical_cpus", "cpu_affinity", "memory_total_mb", "virtualised", "os",
                            "kernel", "python", "sqlite", "psycopg", "project_version", "git_sha", "git_dirty")}
    env["stores"] = {"sqlite": "3.x"}
    cfg = {"workers": 2, "slots": 4, "levels": [2], "steps": 3, "poll": 0.05, "warmup": 1, "duration": 2,
           "repeats": 1, "recovery_repeats": 1, "runtime_env": pb.DEFAULT_RUNTIME_ENV}
    md = pb.render_report({"schema": pb.SCHEMA, "environment": env, "config": cfg, "aggregate": {"sqlite": agg}})
    for needle in ("Single host only", "## Environment", "## Configuration", "### Throughput", "### Latency (ms)",
                   "### CPU and memory", "### Recovery", "kill_to_health_s", "orchestration", "| 2 | submit |"):
        assert needle in md, needle


def test_parse_args_rejects_unknown_store_and_inconsistent_repeats():
    with pytest.raises(SystemExit):
        pb.parse_args(["--out", "x", "--stores", "mysql"])
    with pytest.raises(SystemExit):
        pb.parse_args(["--out", "x", "--repeats", "1", "--recovery-repeats", "2"])
    a = pb.parse_args(["--out", "x", "--stores", "sqlite,postgresql", "--levels", "1,8"])
    assert a.stores == ["sqlite", "postgresql"] and a.levels == [1, 8]
    with pytest.raises(SystemExit):
        pb.parse_args(["--out", "x", "--warmup-min-workflows", "-1"])
    assert pb.parse_args(["--out", "x", "--warmup-min-workflows", "0"]).warmup_min_workflows == 0


def test_runtime_env_matches_runtime_defaults():
    """The benchmark claims to measure the default configuration: keep it in sync with the code."""
    sys.path.insert(0, str(ROOT / "src"))
    from uao.distributed.control import RuntimeConfig  # noqa: E402

    env = {k: v for k, v in os.environ.items() if not k.startswith("UAO_")}
    old = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(env)
        cfg = RuntimeConfig.from_env()
    finally:
        os.environ.clear()
        os.environ.update(old)
    d = pb.DEFAULT_RUNTIME_ENV
    assert float(d["UAO_LEASE_TTL"]) == cfg.lease_ttl
    assert float(d["UAO_PARTITION_TTL"]) == cfg.partition_ttl
    assert float(d["UAO_NODE_TTL"]) == cfg.node_ttl
    assert float(d["UAO_TICK_INTERVAL"]) == cfg.tick_interval
    assert int(d["UAO_PARTITIONS"]) == cfg.partitions
    assert float(d["UAO_RETRY_BASE"]) == cfg.retry_base and float(d["UAO_RETRY_CAP"]) == cfg.retry_cap


def test_stack_roles_measure_the_load_generator_without_its_children():
    """The load generator is the parent of the replica and the workers; counting its tree would double count."""
    class P:
        def __init__(self, pid):
            self.proc = type("X", (), {"pid": pid})()
            self.alive = True

    stub = type("S", (), {})()
    stub.store_kind = "sqlite"
    stub.replica_proc = lambda: P(111)
    stub.cluster = type("C", (), {"workers": {"w0": P(222), "w1": P(333)}})()
    roles = pb.Stack.roles(stub)
    assert roles["client"] == [(os.getpid(), False, False)]
    assert roles["replica"] == [(111, True, True)]
    assert roles["workers"] == [(222, True, True), (333, True, True)]
    assert "postgres" not in roles


def test_window_counts_completions_inside_the_window_whatever_the_submit_time():
    st = pb.LoadState()
    W = pb.WfRecord
    st.wfs = [W("warmup", 1.0, t_done=4.0, status="SUCCEEDED", workflow_id="a"),     # done before t0: warm-up
              W("warmup", 4.0, t_done=6.0, status="SUCCEEDED", workflow_id="b"),     # submitted before t0, done inside
              W("measure", 6.0, t_done=9.0, status="SUCCEEDED", workflow_id="c"),    # inside
              W("measure", 9.0, t_done=12.0, status="SUCCEEDED", workflow_id="d"),   # done after t1
              W("measure", 7.0, t_done=8.0, status="FAILED", workflow_id="e")]       # inside, not a success
    st.reqs = [pb.ReqRecord("poll", 4.9, 5.1, 200), pb.ReqRecord("poll", 6.0, 6.1, 500),
               pb.ReqRecord("submit", 9.9, 10.2, 200)]
    m = pb._window_metrics(st, 5.0, 10.0, steps=3)
    assert m["workflows"]["completed"] == 3 and m["workflows"]["succeeded"] == 2
    assert m["workflows"]["failed_or_error"] == 1 and m["workflows"]["errors"] == ["FAILED"]
    assert m["workflows"]["per_s"] == pytest.approx(0.4) and m["tasks_per_s"] == pytest.approx(1.2)
    assert sorted(m["_ok_ids"]) == ["b", "c"]
    assert m["requests"]["completed"] == 2 and m["requests"]["non_2xx"] == 1
    assert m["latency_ms"]["workflow_e2e_client"]["max"] == pytest.approx(3000.0)
