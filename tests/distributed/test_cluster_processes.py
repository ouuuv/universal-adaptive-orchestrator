"""Multi-process tests: real control-plane replicas, real worker processes, real
kill -9 / SIGSTOP / network cuts, on SQLite and PostgreSQL.

Every assertion about duplicates is measured at the receiving side (the store's
event log or the external EffectSink), not inferred from the code path.
"""

from __future__ import annotations

import json
import time

import pytest
import requests

from harness import TcpProxy, wait_until
from uao.distributed.builtin_manifests import effect_manifest
from uao.store import SqlStore



def _setup_tenant(cluster) -> None:
    cluster.api().post("/v1/admin/tenants", {"tenant_id": "acme", "name": "Acme"})


def _submit(api, steps, **extra) -> str:
    return api.post("/v1/workflows", {"goal": "g", "tenant_id": "acme", "steps": steps, **extra})["workflow_id"]


def _stepper(step_id="s", steps=20, step_seconds=0.1, **extra) -> dict:
    return {"id": step_id, "capability": "uao.builtin.stepper", "operation": "run",
            "input": {"steps": steps, "step_seconds": step_seconds}, **extra}


def _owned(url: str) -> list[int]:
    return requests.get(url + "/v1/ready", timeout=2).json()["owned_partitions"]


def _checkpoint(store_url: str, wf_id: str) -> int:
    s = SqlStore(store_url)
    try:
        row = s.query_one("SELECT checkpoint_json FROM uao_tasks WHERE workflow_id=?", (wf_id,))
        return int((json.loads(row["checkpoint_json"] or "{}") or {}).get("step", 0)) if row else 0
    finally:
        s.close()


def test_multi_replica_crash_and_pause_failover_without_duplicates(make_cluster, store_url):
    cluster = make_cluster(3)
    _setup_tenant(cluster)
    def _spread() -> bool:
        # one consistent read of the authoritative table (per-replica /ready views are not atomic)
        s = SqlStore(store_url)
        try:
            rows = s.query("SELECT owner_id FROM uao_partitions WHERE lease_until > ?", (time.time(),))
        finally:
            s.close()
        return len(rows) == 8 and len({r["owner_id"] for r in rows}) == 3

    wait_until(_spread, 30, msg="8 partitions spread over 3 replicas, one owner each")
    cluster.start_worker("w1", slots=4)
    cluster.start_worker("w2", slots=4)
    api = cluster.api()
    wfs = [_submit(api, [_stepper(steps=15, step_seconds=0.1)]) for _ in range(12)]
    time.sleep(1.0)
    cluster.replica("r0").kill()  # crash: no lease release
    api = cluster.api()
    wfs += [_submit(api, [_stepper(steps=10, step_seconds=0.05)]) for _ in range(6)]
    r1 = cluster.replica("r1")
    r1.pause()  # GC pause / VM freeze longer than the partition TTL
    time.sleep(4.0)
    survivors = [u for p, u in cluster.replicas if p.args[-1] == "r2"]
    wait_until(lambda: len(_owned(survivors[0])) == 8, 20, msg="r2 takes over all partitions")
    r1.resume()
    api = cluster.api()
    for wf_id in wfs:
        api.wait_workflow(wf_id, timeout=90)
    store = SqlStore(store_url)
    try:
        rows = store.query("SELECT task_id, COUNT(*) AS n FROM uao_events WHERE type='task.succeeded'"
                           " GROUP BY task_id")
        assert len(rows) == len(wfs) and all(int(r["n"]) == 1 for r in rows), rows
        epochs = store.query("SELECT partition_id, epoch FROM uao_partitions")
        assert any(int(r["epoch"]) > 1 for r in epochs)
    finally:
        store.close()
    if r1.alive:
        wait_until(lambda: "lost partition" in r1.output(), 15, msg="r1 noticed it lost its partitions")
    else:
        # r1 was frozen while holding the SQLite write lock: a survivor fenced it (ADR-0024), which is the
        # only way the cluster could make progress; PostgreSQL never needs this (server-side timeouts)
        assert store_url.startswith("sqlite") and r1.proc.returncode == -9, r1.proc.returncode
        assert "fenced stalled SQLite writer" in cluster.replica("r2").output()
    assert requests.get(cluster.urls[0] + "/v1/audit/verify", timeout=5,
                        headers={"Authorization": f"Bearer {api.token}"}).json()["ok"]


def _live_owners(store_url: str) -> dict[int, str]:
    s = SqlStore(store_url)
    try:
        rows = s.query("SELECT partition_id, owner_id FROM uao_partitions WHERE lease_until > ?", (time.time(),))
    finally:
        s.close()
    return {int(r["partition_id"]): r["owner_id"] for r in rows}


def test_replica_frozen_inside_write_tx_does_not_starve_survivors(make_cluster, store_url, store_kind, tmp_path):
    """Regression for CI run 49102202060 (tests (py3.14), sqlite).

    A replica that is frozen (SIGSTOP / VM freeze) *while it holds the store write
    lock* must not stop the surviving replicas from taking over. On SQLite the WAL
    write lock of a stopped process is never released by SQLite itself, so before
    the fix every other replica starved until the frozen one was resumed. The
    fault is injected deterministically inside the fenced partition transaction.
    """
    trigger = tmp_path / "freeze-r1.now"
    cluster = make_cluster(1)
    _setup_tenant(cluster)
    cluster.start_replica("r1", UAO_ENABLE_FAULT_INJECTION="1", UAO_FAULT="stop_in_tx",
                          UAO_FAULT_TRIGGER_FILE=str(trigger))
    wait_until(lambda: set(_live_owners(store_url).values()) == {"r0", "r1"} and len(_live_owners(store_url)) == 8,
               30, msg="partitions spread over r0 and r1")
    cluster.start_worker("w1", slots=4)
    api = cluster.api()
    wfs = [_submit(api, [_stepper(steps=10, step_seconds=0.05)]) for _ in range(6)]
    r1 = cluster.replica("r1")
    trigger.write_text("now")
    wait_until(lambda: "fault injection: SIGSTOP at stop_in_tx" in r1.output(), 15, msg="r1 frozen inside a write tx")
    frozen_at = time.monotonic()
    r0_url = next(u for p, u in cluster.replicas if p.args[-1] == "r0")
    wait_until(lambda: len(_owned(r0_url)) == 8, 20, msg="r0 takes over all partitions while r1 is frozen")
    took_over_after = time.monotonic() - frozen_at
    api = cluster.api()
    for wf_id in wfs:
        api.wait_workflow(wf_id, timeout=60)
    store = SqlStore(store_url)
    try:
        rows = store.query("SELECT task_id, COUNT(*) AS n FROM uao_events WHERE type='task.succeeded' GROUP BY task_id")
        assert len(rows) == len(wfs) and all(int(r["n"]) == 1 for r in rows), rows
    finally:
        store.close()
    r0 = cluster.replica("r0")
    if store_kind == "sqlite":
        # the stalled lock holder is fenced (SIGKILL); SQLite rolls back its uncommitted transaction
        wait_until(lambda: not r1.alive, 10, msg="frozen SQLite writer fenced")
        assert r1.proc.returncode == -9, r1.proc.returncode
        assert "fenced stalled SQLite writer" in r0.output() and "replica_id=r1" in r0.output()
    else:
        # PostgreSQL terminates the idle-in-transaction session server-side; the replica survives
        r1.resume()
        wait_until(lambda: "lost partition" in r1.output(), 20, msg="r1 noticed it lost its partitions")
    print(f"takeover after freeze: {took_over_after:.2f}s ({store_kind})")
    assert requests.get(r0_url + "/v1/audit/verify", timeout=5,
                        headers={"Authorization": f"Bearer {api.token}"}).json()["ok"]


def test_worker_kill_reroutes_and_resumes_from_checkpoint(make_cluster, store_url):
    cluster = make_cluster(1)
    _setup_tenant(cluster)
    w1 = cluster.start_worker("w1")
    api = cluster.api()
    wf_id = _submit(api, [_stepper(steps=40, step_seconds=0.1)])
    wait_until(lambda: _checkpoint(store_url, wf_id) >= 5, 30, msg="checkpoint progress")
    w1.kill()
    cluster.start_worker("w2")
    wf = api.wait_workflow(wf_id, timeout=60)
    t = wf["tasks"][0]
    assert t["attempt"] == 2
    assert t["output"]["resumed_from"] >= 5 and t["output"]["steps_done"] == 40
    events = [e["type"] for e in api.get(f"/v1/workflows/{wf_id}/events")]
    assert "task.lease_expired" in events or "task.requeued" in events, events


@pytest.mark.parametrize("fault", ["crash_after_effect", "crash_after_begin"])
def test_side_effect_not_duplicated_after_worker_crash(make_cluster, store_url, sink, fault):
    cluster = make_cluster(1, env={"UAO_EGRESS_ALLOWLIST": f"127.0.0.1:{sink.port}"})
    _setup_tenant(cluster)
    api = cluster.api()
    api.post("/v1/capabilities", {"manifest": effect_manifest("acme.payment", sink.url), "tenant_id": "*"})
    for target in ("quarantined", "inspected", "tested", "approved", "active"):
        api.post("/v1/capabilities/acme.payment/transition", {"target": target})
    w1 = cluster.start_worker("w1", env={"UAO_ENABLE_FAULT_INJECTION": "1", "UAO_FAULT": f"{fault}:acme.payment"})
    wf_id = _submit(api, [{"id": "pay", "capability": "acme.payment", "operation": "post", "input": {"data": 7}}])
    wait_until(lambda: not w1.alive, 30, msg="worker crashed by fault injection")
    cluster.start_worker("w2")
    wf = api.wait_workflow(wf_id, timeout=60)
    assert sum(sink.posts.values()) == 1, sink.posts  # measured at the external system
    [key] = sink.posts
    assert wf["tasks"][0]["output"]["receipt"] == sink.receipts[key]
    store = SqlStore(store_url)
    try:
        assert store.scalar("SELECT state FROM uao_effects") == "APPLIED"
        kinds = [r["kind"] for r in store.query("SELECT kind FROM uao_dispatch ORDER BY enqueued_at")]
    finally:
        store.close()
    assert "reconcile" in kinds


def _site_cluster(make_cluster):
    cluster = make_cluster(1)
    _setup_tenant(cluster)
    port = int(cluster.urls[0].rsplit(":", 1)[1])
    proxy = TcpProxy(port)
    return cluster, proxy


def test_site_partition_safe_stop_then_reroute(make_cluster, store_url):
    cluster, proxy = _site_cluster(make_cluster)
    try:
        remote = cluster.start_worker("plant1-a", servers=[proxy.url], site="plant-1")
        api = cluster.api()
        wf_id = _submit(api, [_stepper(steps=60, step_seconds=0.1, offline_policy="safe_stop",
                                       requirements={"site": "plant-1"})])
        wait_until(lambda: _checkpoint(store_url, wf_id) >= 3, 30, msg="progress before partition")
        proxy.cut()
        cut_at = time.monotonic()
        wait_until(lambda: "safe stop" in remote.output() or "CANCELED" in remote.output()
                   or _checkpoint(store_url, wf_id) < 60, 10)
        cluster.start_worker("plant1-b", site="plant-1")
        wf = api.wait_workflow(wf_id, timeout=60)
        t = wf["tasks"][0]
        assert t["attempt"] >= 2 and t["output"]["resumed_from"] >= 3
        assert time.monotonic() - cut_at < 60
        proxy.restore()
        time.sleep(2)
        store = SqlStore(store_url)
        try:
            n = store.scalar("SELECT COUNT(*) FROM uao_events WHERE type='task.succeeded'")
        finally:
            store.close()
        assert n == 1
    finally:
        proxy.close()


def test_site_partition_store_and_forward_completes_offline(make_cluster, store_url):
    cluster, proxy = _site_cluster(make_cluster)
    try:
        remote = cluster.start_worker("plant1-a", servers=[proxy.url], site="plant-1")
        api = cluster.api()
        wf_id = _submit(api, [_stepper(steps=30, step_seconds=0.1, offline_policy="store_and_forward",
                                       offline_grace_seconds=20, requirements={"site": "plant-1"})])
        wait_until(lambda: _checkpoint(store_url, wf_id) >= 3, 30, msg="progress before partition")
        proxy.cut()
        time.sleep(4.5)  # longer than the 2s lease TTL; the task keeps running locally
        assert remote.alive
        assert api.workflow(wf_id)["status"] == "RUNNING"
        proxy.restore()
        wf = api.wait_workflow(wf_id, timeout=40)
        t = wf["tasks"][0]
        assert t["attempt"] == 1 and t["output"]["resumed_from"] == 0 and t["output"]["steps_done"] == 30
    finally:
        proxy.close()


def test_node_drain_upgrade_and_deregister(make_cluster, store_url):
    cluster = make_cluster(1)
    _setup_tenant(cluster)
    w1 = cluster.start_worker("w1", extra_args=["--exit-when-drained"])
    api = cluster.api()
    node_id = cluster.node_id("w1")
    wf_id = _submit(api, [_stepper(steps=20, step_seconds=0.1)])
    wait_until(lambda: _checkpoint(store_url, wf_id) >= 2, 30)
    api.post(f"/v1/nodes/{node_id}/drain", {"reason": "upgrade to 0.3.0"})
    wf2 = _submit(api, [_stepper(steps=2, step_seconds=0.01)])
    wf = api.wait_workflow(wf_id, timeout=40)
    assert wf["tasks"][0]["attempt"] == 1  # in-flight work finished on the draining node
    wait_until(lambda: not w1.alive, 20, msg="drained worker exits")
    assert w1.proc.returncode == 0
    assert api.workflow(wf2)["status"] in ("RUNNING", "PENDING")  # not claimed while draining
    api.post(f"/v1/nodes/{node_id}/undrain")
    cluster.start_worker("w1", version="0.3.0", enroll=False)  # same identity, new version
    api.wait_workflow(wf2, timeout=40)
    node = next(n for n in api.get("/v1/nodes") if n["node_id"] == node_id)
    assert node["version"] == "0.3.0"
    api.post(f"/v1/nodes/{node_id}/deregister", {"reason": "decommission"})
    wait_until(lambda: not cluster.workers["w1"].alive, 20, msg="deregistered worker stops")
    cred = json.loads((cluster.workdir / "w1.cred.json").read_text())
    resp = requests.post(cluster.urls[0] + f"/v1/nodes/{node_id}/heartbeat", json={"leases": []}, timeout=5,
                         headers={"Authorization": f"Bearer {cred['token']}"})
    assert resp.status_code in (401, 403)
    history = [h["type"] for h in api.get(f"/v1/nodes/{node_id}/history")]
    assert history[:2] == ["registered", "drain"] and "re-registered" in history and history[-1] == "deregister"
    # UAO-P06-103 acceptance "with audit": every lifecycle step is in the hash-chained audit log, which verifies
    rows, after = [], 0
    while batch := api.get(f"/v1/audit?after={after}"):
        rows += batch
        after = batch[-1]["seq"]
    node_actions = [r["action"] for r in rows if r["resource_type"] == "node" and r["resource_id"] == node_id]
    assert node_actions[:3] == ["node.register", "node.drain", "node.undrain"]
    assert "node.reregister" in node_actions and node_actions[-1] == "node.deregister"
    assert api.get("/v1/audit/verify")["ok"] is True


def test_outbox_webhook_retries_then_dlq_and_replay(make_cluster, sink):
    cluster = make_cluster(1, env={"UAO_EGRESS_ALLOWLIST": f"127.0.0.1:{sink.port}",
                                   "UAO_OUTBOX_WEBHOOKS": f"{sink.url}/webhook", "UAO_OUTBOX_MAX_ATTEMPTS": "3"})
    _setup_tenant(cluster)
    cluster.start_worker("w1")
    api = cluster.api()
    sink.fail_webhooks = 2
    wf_id = _submit(api, [{"id": "a", "capability": "uao.builtin.uppercase", "operation": "transform",
                           "input": {"text": "x"}}])
    api.wait_workflow(wf_id)
    wait_until(lambda: any(m["topic"] == "workflow.succeeded" and m["ordering_key"] == wf_id
                           for m in sink.webhooks), 30, msg="webhook delivered after retries")
    mine = [m for m in sink.webhooks if m["ordering_key"] == wf_id]
    assert [m["topic"] for m in mine] == ["workflow.submitted", "task.succeeded", "workflow.succeeded"]
    sink.always_fail_webhooks = True
    # UAO-P06-111: the step carries a valid input; it used to omit the required "text" and passed only because
    # input_schema was not enforced. The test is about webhook DLQ/replay, not about the step input.
    wf2 = _submit(api, [{"id": "a", "capability": "uao.builtin.uppercase", "operation": "transform",
                         "input": {"text": "y"}}])
    api.wait_workflow(wf2)
    dl = wait_until(lambda: api.get("/v1/dlq"), 60, msg="dead letters")
    sink.always_fail_webhooks = False
    api.post(f"/v1/dlq/{dl[0]['id']}/replay")
    wait_until(lambda: any(m["message_id"] == dl[0]["message_id"] for m in sink.webhooks), 30, msg="replayed")


def test_backpressure_returns_429(make_cluster):
    cluster = make_cluster(1)
    _setup_tenant(cluster)
    api = cluster.api()
    api.request("PUT", "/v1/admin/tenants/acme/quotas", {"max_active_workflows": 2})
    _submit(api, [_stepper(steps=1)])
    _submit(api, [_stepper(steps=1)])
    resp = api.request("POST", "/v1/workflows", {"goal": "g", "tenant_id": "acme", "steps": [_stepper(steps=1)]},
                       expect=429)
    assert "quota" in json.dumps(resp).lower() or "overload" in json.dumps(resp).lower()


def test_cli_against_live_cluster(make_cluster, tmp_path):
    import subprocess
    import sys

    from harness import ROOT, _env

    cluster = make_cluster(1)

    def uao(*args: str) -> str:
        res = subprocess.run([sys.executable, "-m", "uao.cli", "dist", "--server", cluster.urls[0],
                              "--token-file", str(cluster.token_file), "--store", cluster.store_url, *args],
                             capture_output=True, text=True, env=_env(), cwd=str(ROOT), timeout=60)
        assert res.returncode == 0, res.stdout + res.stderr
        return res.stdout

    assert '"tenant_id": "*"' in uao("whoami")
    uao("tenant", "acme", "--name", "Acme")
    uao("enroll", "--pool", "default", "--out", str(tmp_path / "e.tok"))
    assert (tmp_path / "e.tok").stat().st_mode & 0o077 == 0
    uao("principal", "--tenant", "acme", "--name", "ops", "--role", "operator", "--out", str(tmp_path / "ops.tok"))
    req = tmp_path / "wf.json"
    req.write_text(json.dumps({"goal": "cli", "tenant_id": "acme", "steps": [_stepper(steps=1)]}))
    wf_id = json.loads(uao("submit", str(req)))["workflow_id"]
    cluster.start_worker("w1")
    cluster.api().wait_workflow(wf_id)
    assert '"ok": true' in uao("audit", "verify")
    assert json.loads(uao("schema"))["schema_version"] == 3  # migration 3: workflow site scope (ADR-0025)
    uao("backup", str(tmp_path / "b.jsonl.gz"))
    assert (tmp_path / "b.jsonl.gz").stat().st_size > 0
