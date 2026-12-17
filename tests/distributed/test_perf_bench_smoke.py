"""UAO-P10-102: the benchmark tool runs end to end against real processes and emits consistent output.

This is a smoke test of the tool (tiny load, one repeat), not a performance test: it asserts the
schema and internal invariants of the measurements, never a numeric performance target.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_perf_bench_smoke_produces_complete_consistent_measurements(store_kind, tmp_path):
    out = tmp_path / "out"
    env = dict(os.environ)
    cmd = [sys.executable, str(ROOT / "tools" / "perf_bench.py"), "--stores", store_kind, "--levels", "1,3",
           "--warmup", "1", "--warmup-min-workflows", "1", "--duration", "3", "--repeats", "1", "--recovery-repeats", "1",
           "--workdir", str(tmp_path / "work"), "--out", str(out)]
    p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    res = json.loads((out / "result.json").read_text())
    assert res["schema"] == "uao-perf-bench/1" and res["incomplete"] == []
    env_ = res["environment"]
    for k in ("cpu_model", "logical_cpus", "memory_total_mb", "os", "python", "git_sha", "project_version",
              "code_sha256"):
        assert env_[k], k
    assert env_["scope"] == "single-host" and env_["stores"][store_kind]
    [rep] = res["runs"][store_kind]
    assert [m["concurrency"] for m in rep["levels"]] == [1, 3]
    for m in rep["levels"]:
        assert m["workflows"]["succeeded"] > 0 and m["workflows"]["failed_or_error"] == 0
        assert m["workflows"]["per_s"] > 0
        # both are counts over the same window; since the warm-up end is clock-based the window is not a round
        # number, so n*3/w and (n/w)*3 can differ in the last bits (CI run 50110733180, py3.14)
        assert m["tasks_per_s"] == pytest.approx(m["workflows"]["per_s"] * 3, rel=1e-12)
        assert m["requests"]["per_s"] > 0 and m["requests"]["non_2xx"] == 0
        assert m["warmup"]["workflows_discarded"] > 0          # warm-up really happened and was excluded
        assert m["warmup"]["seconds_actual"] >= m["warmup"]["seconds"]
        assert m["warmup"]["min_workflows_met"] is True and m["warmup"]["completed_at_window_start"] >= 1
        for key, s in m["latency_ms"].items():
            assert s["n"] > 0, key
            assert 0 <= s["min"] <= s["p50"] <= s["p95"] <= s["p99"] <= s["max"], key
        lat = m["latency_ms"]
        # orchestration + worker side == server end to end, per workflow; so the medians cannot exceed it
        assert lat["orchestration"]["p50"] <= lat["workflow_e2e_server"]["p50"]
        roles = m["resources"]
        assert roles["samples"] >= 2
        assert roles["replica"]["cpu_seconds"] > 0 and roles["replica"]["rss_mb_max"] > 0
        assert roles["workers"]["rss_mb_max"] > 0 and roles["client"]["rss_mb_max"] > 0
        if store_kind == "postgresql" and os.environ.get("UAO_BENCH_PG_PIDFILE"):
            assert roles["postgres"]["rss_mb_max"] > 0
    rr = rep["recovery"]["replica"][0]
    assert rr["kill_to_health_s"] <= rr["kill_to_ready_all_partitions_s"] <= rr["kill_to_new_workflow_succeeded_s"]
    assert rr["inflight_not_succeeded"] == []
    wr = rep["recovery"]["worker"][0]
    assert wr["kill_to_node_reregistered_s"] is not None and wr["kill_to_new_workflow_succeeded_s"] is not None
    # re-registration is produced by the NEW process, so it cannot precede its start-up (a Python process
    # plus an HTTP round trip takes well over 50 ms); a value at the restart instant means a stale signal
    assert wr["kill_to_node_reregistered_s"] - wr["kill_to_restart_issued_s"] > 0.05
    # the node's task time comes from a store timestamp, the re-registration from polling (0.05 s): allow lag
    assert wr["kill_to_restarted_node_completed_task_s"] is not None
    assert wr["kill_to_node_reregistered_s"] <= wr["kill_to_restarted_node_completed_task_s"] + 0.25
    assert wr["inflight_not_succeeded"] == []
    md = (out / "report.md").read_text()
    assert "Single host only" in md and store_kind in md
