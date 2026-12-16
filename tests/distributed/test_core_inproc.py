"""Deterministic in-process tests of the distributed core on SQLite and PostgreSQL.

These drive the ControlPlane (API-side operations) and Coordinators (partition
owners) directly, without HTTP, so failure interleavings can be forced exactly.
Multi-process tests with real kills/partitions live in test_cluster_processes.py.
"""

from __future__ import annotations

import threading
import uuid
import time

import pytest

from inproc import Env
from uao.config import Settings
from uao.connectors import ConnectorRegistry, InvocationContext
from uao.distributed import control as control_module
from uao.distributed.audit import verify_chain
from uao.distributed.backup import backup, restore
from uao.distributed.builtin_manifests import effect_manifest
from uao.distributed.common import Conflict, DistError, Fenced, Forbidden, NotFound, Overloaded, partition_for
from uao.distributed.coordinator import Coordinator
from uao.distributed.outbox import OutboxPublisher
from uao.errors import UAOError
from uao.models import CapabilityManifest
from uao.store import SqlStore, migrate, rollback, schema_version
from uao.store.migrations import applied_versions


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    yield e
    e.close()


def submit(env: Env, steps: list[dict], actor=None, **extra) -> str:
    res = env.cp.submit_workflow(actor or env.admin, {"goal": "test goal", "tenant_id": "acme", "steps": steps,
                                                      **extra})
    return res["workflow_id"]


def wf(env: Env, wf_id: str) -> dict:
    return env.cp.get_workflow(env.admin, wf_id)


def task(env: Env, wf_id: str, step: str) -> dict:
    return next(t for t in wf(env, wf_id)["tasks"] if t["step_id"] == step)


def run_inline(env: Env, node_id: str, node, *, max_items: int = 4) -> list[dict]:
    """Claim and execute like a worker would (idempotent operations only)."""
    items = env.cp.claim(node, node_id, max_items)
    registry = ConnectorRegistry(Settings())
    for item in items:
        connector = registry.create(CapabilityManifest.model_validate(item["manifest"]))
        ctx = InvocationContext(task_id=item["task_id"], workflow_id=item["workflow_id"], trace_id="t",
                                tenant_id=item["tenant_id"], idempotency_key=item["idempotency_key"])
        try:
            out = connector.invoke(item["operation"], item["input"], ctx).output
            env.cp.report(node, node_id, {"dispatch_id": item["dispatch_id"], "lease_token": item["lease_token"],
                                          "kind": "result", "payload": {"output": out}})
        except UAOError as exc:
            env.cp.report(node, node_id, {"dispatch_id": item["dispatch_id"], "lease_token": item["lease_token"],
                                          "kind": "failure", "payload": {"error": {"code": exc.category.value,
                                                                                   "retryable": exc.retryable}}})
    return items


def drive(env: Env, node_id: str, node, wf_id: str, *, until=("SUCCEEDED", "FAILED", "COMPENSATED", "CANCELED"),
          rounds: int = 200) -> dict:
    for _ in range(rounds):
        env.tick()
        state = wf(env, wf_id)
        if state["status"] in until:
            return state
        run_inline(env, node_id, node)
        time.sleep(0.01)
    raise AssertionError(f"workflow did not finish: {wf(env, wf_id)}")


TWO_STEPS = [
    {"id": "a", "capability": "uao.builtin.text-normalizer", "operation": "normalize",
     "input": {"text": "  Hello   World "}},
    {"id": "b", "capability": "uao.builtin.word-counter", "operation": "count",
     "input": {"text": "${a.output.normalized_text}"}, "depends_on": ["a"]},
]


# ---------------------------------------------------------------------------- store
def test_migrations_are_versioned_reversible_and_non_destructive(store_url):
    store = SqlStore(store_url)
    assert migrate(store) == [1, 2, 3]
    assert migrate(store) == []  # idempotent
    store.execute("INSERT INTO uao_tenants(tenant_id, name, quotas_json, created_at) VALUES ('t1','T','{}',1)")
    store.execute("INSERT INTO uao_facts(fact_id, tenant_id, subject_id, predicate, value_json, source, owner,"
                  " observed_at, valid_from, scope, trust, recorded_by, recorded_at)"
                  " VALUES ('f1','t1','e1','p','1','s','o',1,1,'tenant','internal','x',1)")
    with pytest.raises(Exception, match="roll back later migrations first"):
        rollback(store, 1)
    with pytest.raises(Exception, match="roll back later migrations first"):
        rollback(store, 2)
    rollback(store, 3)
    assert schema_version(store) == 2
    rollback(store, 2)
    assert schema_version(store) == 1
    rollback(store, 1)
    assert schema_version(store) == 0
    # data was renamed aside, not dropped
    assert store.scalar("SELECT COUNT(*) FROM uao_tenants__retired_v1") == 1
    assert store.scalar("SELECT COUNT(*) FROM uao_facts__retired_v2") == 1
    assert store.scalar("SELECT COUNT(*) FROM uao_workflow_sites__retired_v3") == 0
    assert migrate(store) == [1, 2, 3]
    assert store.scalar("SELECT name FROM uao_tenants WHERE tenant_id='t1'") == "T"
    assert store.scalar("SELECT predicate FROM uao_facts WHERE fact_id='f1'") == "p"
    # tampering with an applied migration is detected
    store.execute("UPDATE uao_schema_migrations SET checksum='x' WHERE version=1")
    with pytest.raises(Exception, match="checksum mismatch"):
        migrate(store)
    assert applied_versions(store)[1]["state"] == "applied"
    store.close()


# ---------------------------------------------------------------------------- leases & fencing
def test_partition_ownership_and_fencing_rejects_stale_owner(env):
    a, b = env.coordinator("A"), env.coordinator("B")
    a.tick()
    assert sorted(a.owned) == [0, 1, 2, 3]
    epochs_a = dict(a.owned)
    wf_id = submit(env, TWO_STEPS)
    # A is "paused" past its lease: simulate by expiring the lease in the store
    env.store.execute("UPDATE uao_partitions SET lease_until=0")
    env.store.execute("UPDATE uao_replicas SET last_seen=0 WHERE replica_id='A'")
    b.tick()
    assert sorted(b.owned) == [0, 1, 2, 3]
    assert all(b.owned[p] == epochs_a[p] + 1 for p in b.owned)
    events_before = env.store.scalar("SELECT COUNT(*) FROM uao_events")
    for pid in range(4):
        with pytest.raises(Fenced):
            a.process_partition_once(pid)
    assert env.store.scalar("SELECT COUNT(*) FROM uao_events") == events_before  # nothing committed by A
    a.tick()  # renew fails -> A drops everything
    assert a.owned == {}
    node_id, node = env.node()
    env.coords.remove(a)
    state = drive(env, node_id, node, wf_id)
    assert state["status"] == "SUCCEEDED"


def test_concurrent_coordinators_never_commit_with_two_owners(env):
    """3 coordinators race for 4 partitions with forced lease expiries; every committed
    decision must carry a strictly ordered (epoch -> single owner) history per partition."""
    coords = [env.coordinator(n) for n in ("A", "B", "C")]
    original = coords[0]._process_partition.__func__

    def marked(self, tx, pid, epoch):
        original(self, tx, pid, epoch)
        tx.execute("INSERT INTO uao_events(event_id, type, tenant_id, data_json, time) VALUES (?,?,?,?,?)",
                   (f"m-{time.time_ns()}-{self.replica_id}-{pid}", "test.commit", "*",
                    f'{{"pid": {pid}, "epoch": {epoch}, "owner": "{self.replica_id}"}}', time.time()))

    for c in coords:
        c._process_partition = marked.__get__(c)
    stop = time.monotonic() + 4
    errors: list[BaseException] = []

    def loop(c):
        try:
            while time.monotonic() < stop:
                c.tick()
                time.sleep(0.01)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def chaos():
        while time.monotonic() < stop:
            time.sleep(0.3)
            env.store.execute("UPDATE uao_partitions SET lease_until=0 WHERE partition_id=?",
                              (int(time.time() * 10) % 4,))

    threads = [threading.Thread(target=loop, args=(c,)) for c in coords] + [threading.Thread(target=chaos)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    import json

    rows = env.store.query("SELECT data_json FROM uao_events WHERE type='test.commit' ORDER BY seq")
    assert len(rows) > 50
    last_epoch: dict[int, int] = {}
    owner_of: dict[tuple[int, int], str] = {}
    for r in rows:
        d = json.loads(r["data_json"])
        key = (d["pid"], d["epoch"])
        assert owner_of.setdefault(key, d["owner"]) == d["owner"], f"two owners committed for {key}"
        assert d["epoch"] >= last_epoch.get(d["pid"], 0), "commit with an older epoch after a newer one"
        last_epoch[d["pid"]] = d["epoch"]
    assert max(last_epoch.values()) > 1  # ownership actually moved


# ---------------------------------------------------------------------------- dispatch & leases
def test_stale_report_after_reclaim_is_stored_but_not_applied(env):
    c = env.coordinator("A")
    c.tick()
    wf_id = submit(env, TWO_STEPS[:1])
    env.tick()
    n1, p1 = env.node()
    n2, p2 = env.node()
    [item] = env.cp.claim(p1, n1, 1)
    env.store.execute("UPDATE uao_dispatch SET lease_until=0 WHERE dispatch_id=?", (item["dispatch_id"],))
    env.tick()  # reclaim -> requeue (idempotent)
    assert env.cp.heartbeat(p1, n1, [{"dispatch_id": item["dispatch_id"], "lease_token": item["lease_token"]}])[
        "revoked"] == [item["dispatch_id"]]
    env.tick()
    [item2] = env.cp.claim(p2, n2, 1)
    assert item2["attempt"] == 2
    env.cp.report(p1, n1, {"dispatch_id": item["dispatch_id"], "lease_token": item["lease_token"], "kind": "result",
                           "payload": {"output": {"from": "stale"}}})
    env.cp.report(p2, n2, {"dispatch_id": item2["dispatch_id"], "lease_token": item2["lease_token"],
                           "kind": "result", "payload": {"output": {"from": "fresh"}}})
    env.tick(2)
    t = task(env, wf_id, "a")
    assert t["status"] == "SUCCEEDED" and t["output"] == {"from": "fresh"}
    outcomes = {r["outcome"] for r in env.store.query("SELECT outcome FROM uao_reports")}
    assert outcomes == {"stale", "succeeded"}
    with pytest.raises(Forbidden):  # a node cannot report on another node's dispatch
        env.cp.report(p1, n1, {"dispatch_id": item2["dispatch_id"], "lease_token": "x", "kind": "result"})


def test_claim_matching_pool_site_labels_trust_and_tenant(env):
    env.cp.create_tenant(env.admin, "beta", "Beta")
    env.coordinator("A")
    env.tick()
    steps = [{"id": "x", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "a"},
              "requirements": {"pool": "gpu", "site": "plant-1", "labels": {"zone": "z1"}, "trust": "high"}}]
    submit(env, steps)
    env.tick()
    wrong_pool = env.node(pool="default", site="plant-1", trust="high", labels={"zone": "z1"})
    wrong_site = env.node(pool="gpu", site="plant-2", trust="high", labels={"zone": "z1"})
    wrong_label = env.node(pool="gpu", site="plant-1", trust="high", labels={"zone": "z2"})
    low_trust = env.node(pool="gpu", site="plant-1", trust="standard", labels={"zone": "z1"})
    other_tenant = env.node(pool="gpu", site="plant-1", trust="high", labels={"zone": "z1"}, tenant="beta")
    for nid, p in (wrong_pool, wrong_site, wrong_label, low_trust, other_tenant):
        assert env.cp.claim(p, nid, 4) == []
    right = env.node(pool="gpu", site="plant-1", trust="high", labels={"zone": "z1"}, tenant="acme")
    assert len(env.cp.claim(right[1], right[0], 4)) == 1


# ---------------------------------------------------------------------------- effect ledger
def _effect_capability(env: Env, cap_id: str, *, reconcile: bool) -> None:
    env.cp.register_capability(env.admin, effect_manifest(cap_id, "http://127.0.0.1:9", with_reconcile=reconcile),
                               tenant_id="*")
    for target in ("quarantined", "inspected", "tested", "approved", "active"):
        env.cp.transition_capability(env.admin, cap_id, target)


def test_unknown_effect_is_reconciled_not_repeated(env):
    _effect_capability(env, "test.effect", reconcile=True)
    env.coordinator("A")
    env.tick()
    wf_id = submit(env, [{"id": "pay", "capability": "test.effect", "operation": "post", "input": {"data": 1}}])
    env.tick()
    n1, p1 = env.node()
    [item] = env.cp.claim(p1, n1, 1)
    assert item["idempotent"] is False
    assert env.cp.effect_begin(p1, n1, item)["decision"] == "proceed"
    # worker crashes after applying the effect, before recording it
    env.store.execute("UPDATE uao_dispatch SET lease_until=0 WHERE dispatch_id=?", (item["dispatch_id"],))
    env.tick()
    assert task(env, wf_id, "pay")["status"] == "RECONCILING"
    n2, p2 = env.node()
    [rec] = env.cp.claim(p2, n2, 1)
    assert rec["kind"] == "reconcile" and rec["operation"] == "status" and rec["idempotent"] is True
    env.cp.report(p2, n2, {"dispatch_id": rec["dispatch_id"], "lease_token": rec["lease_token"], "kind": "result",
                           "payload": {"output": {"applied": True, "receipt": "r1"}}})
    env.tick(2)
    t = task(env, wf_id, "pay")
    assert t["status"] == "SUCCEEDED" and t["output"]["receipt"] == "r1"
    assert env.store.scalar("SELECT state FROM uao_effects") == "APPLIED"
    # no execute dispatch was ever issued twice for this task
    assert env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE kind='execute'") == 1


def test_unknown_effect_without_reconcile_needs_human_and_resumes(env):
    _effect_capability(env, "test.effect2", reconcile=False)
    env.coordinator("A")
    env.tick()
    wf_id = submit(env, [{"id": "pay", "capability": "test.effect2", "operation": "post", "input": {}}])
    env.tick()
    n1, p1 = env.node()
    [item] = env.cp.claim(p1, n1, 1)
    env.cp.effect_begin(p1, n1, item)
    env.store.execute("UPDATE uao_dispatch SET lease_until=0")
    env.tick()
    assert task(env, wf_id, "pay")["status"] == "NEEDS_RECONCILIATION"
    [apr] = env.cp.list_approvals(env.admin)
    assert apr["kind"] == "reconcile"
    operator = env.user("acme", ["operator"])
    with pytest.raises(DistError):
        env.cp.decide_approval(operator, apr["approval_id"], "approve", scope=apr["scope_hash"])  # no resolution
    env.cp.decide_approval(operator, apr["approval_id"], "approve", scope=apr["scope_hash"], resolution="not_applied")
    env.tick(2)
    [item2] = env.cp.claim(p1, n1, 1)
    assert env.cp.effect_begin(p1, n1, item2)["decision"] == "proceed"
    env.cp.effect_finish(p1, n1, {**item2, "outcome": "applied", "result": {"ok": 1}})
    # a duplicate delivery of the same task now short-circuits from the ledger
    env.store.execute("UPDATE uao_dispatch SET lease_until=0 WHERE dispatch_id=?", (item2["dispatch_id"],))
    env.tick(2)
    t = task(env, wf_id, "pay")
    assert t["status"] == "SUCCEEDED" and t["output"] == {"ok": 1}


# ---------------------------------------------------------------------------- workflow semantics
def test_retry_with_backoff_then_fail(env):
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, [{"id": "f", "capability": "uao.builtin.failing-tool", "operation": "fail",
                          "max_attempts": 3}])
    state = drive(env, nid, node, wf_id)
    assert state["status"] == "FAILED"
    t = task(env, wf_id, "f")
    assert t["attempt"] == 3 and t["status"] == "FAILED"
    kinds = [e["type"] for e in env.cp.events(env.admin, wf_id)]
    assert kinds.count("task.retry_scheduled") == 2


def test_saga_compensation_runs_in_reverse(env):
    env.coordinator("A")
    nid, node = env.node()
    comp = {"capability": "uao.builtin.text-normalizer", "operation": "normalize",
            "input": {"text": "undo ${original.output.text}"}}
    wf_id = submit(env, [
        {"id": "a", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "x"},
         "compensate": comp},
        {"id": "b", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "y"},
         "compensate": comp, "depends_on": ["a"]},
        {"id": "c", "capability": "uao.builtin.failing-tool", "operation": "fail", "max_attempts": 1,
         "depends_on": ["b"]},
    ])
    state = drive(env, nid, node, wf_id)
    assert state["status"] == "COMPENSATED", state
    by = {t["step_id"]: t for t in state["tasks"]}
    assert by["a"]["status"] == by["b"]["status"] == "COMPENSATED"
    assert by["compensate:b"]["output"]["normalized_text"] == "undo Y"
    assert by["compensate:b"]["finished_at"] <= by["compensate:a"]["finished_at"]


def test_pause_resume_cancel(env):
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, TWO_STEPS)
    env.cp.command(env.admin, wf_id, "pause")
    env.tick(3)
    assert wf(env, wf_id)["paused"] and run_inline(env, nid, node) == []
    env.cp.command(env.admin, wf_id, "resume")
    assert drive(env, nid, node, wf_id)["status"] == "SUCCEEDED"
    wf2 = submit(env, TWO_STEPS)
    env.tick()
    env.cp.command(env.admin, wf2, "cancel")
    env.tick(2)
    state = wf(env, wf2)
    assert state["status"] == "CANCELED" and all(t["status"] == "CANCELED" for t in state["tasks"])
    assert env.cp.claim(node, nid, 4) == []


def test_two_person_approval_with_scope_binding(env):
    env.coordinator("A")
    nid, node = env.node()
    submitter = env.user("acme", ["submitter"])
    a1, a2 = env.user("acme", ["approver"]), env.user("acme", ["approver"])
    wf_id = submit(env, [{"id": "s", "capability": "uao.builtin.uppercase", "operation": "transform",
                          "input": {"text": "go"}, "requires_approval": True, "required_approvals": 2}],
                   actor=submitter)
    env.tick(2)
    [apr] = env.cp.list_approvals(a1)
    with pytest.raises(Forbidden):
        env.cp.decide_approval(submitter, apr["approval_id"], "approve", scope=apr["scope_hash"])
    with pytest.raises(Conflict):
        env.cp.decide_approval(a1, apr["approval_id"], "approve", scope="tampered")
    assert env.cp.decide_approval(a1, apr["approval_id"], "approve", scope=apr["scope_hash"])["status"] == "PENDING"
    with pytest.raises(Conflict):
        env.cp.decide_approval(a1, apr["approval_id"], "approve", scope=apr["scope_hash"])
    env.tick(2)
    assert run_inline(env, nid, node) == []  # still gated
    assert env.cp.decide_approval(a2, apr["approval_id"], "approve", scope=apr["scope_hash"])["status"] == "APPROVED"
    assert drive(env, nid, node, wf_id)["status"] == "SUCCEEDED"


def test_quotas_backpressure_deadline_and_budget(env):
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_active_workflows": 1, "max_inflight_tasks": 1})
    wf1 = submit(env, [{"id": f"s{i}", "capability": "uao.builtin.uppercase", "operation": "transform",
                        "input": {"text": "q"}} for i in range(3)])
    with pytest.raises(Overloaded):
        submit(env, TWO_STEPS)
    env.tick(3)
    assert env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE state IN ('QUEUED','LEASED')") == 1
    assert drive(env, nid, node, wf1)["status"] == "SUCCEEDED"
    env.cp.set_quotas(env.admin, "acme", {})
    late = submit(env, [{"id": "s", "capability": "uao.builtin.uppercase", "operation": "transform"}],
                  deadline_seconds=0.05)
    time.sleep(0.1)
    env.tick(2)
    assert wf(env, late)["error"]["code"] == "DEADLINE_EXCEEDED"
    poor = submit(env, TWO_STEPS, budget={"max_cost": 1})
    state = drive(env, nid, node, poor)
    assert state["status"] == "FAILED" and task(env, poor, "b")["error"]["code"] == "BUDGET_EXCEEDED"


def test_capability_inflight_quota_limits_only_that_capability(env):
    """P06-108: a per-capability in-flight limit holds back only that capability."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_capability": 1})
    steps = [
        {"id": "u1", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "a"}},
        {"id": "u2", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "b"}},
        {"id": "n1", "capability": "uao.builtin.text-normalizer", "operation": "normalize",
         "input": {"text": "  x  "}},
    ]

    def inflight(capability: str) -> int:
        return env.store.scalar(
            "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks t ON t.task_id=d.task_id"
            " WHERE d.tenant_id='acme' AND d.state IN ('QUEUED','LEASED') AND t.capability_id=?",
            (capability,))

    wf_id = submit(env, steps)
    env.tick(2)
    assert inflight("uao.builtin.uppercase") == 1          # second uppercase is held back
    assert inflight("uao.builtin.text-normalizer") == 1    # other capabilities are not blocked
    assert env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks t ON t.task_id=d.task_id"
        " WHERE t.workflow_id=? AND t.step_id='u2'", (wf_id,)) == 0
    assert drive(env, nid, node, wf_id)["status"] == "SUCCEEDED"
    env.cp.set_quotas(env.admin, "acme", {})


def test_workflow_inflight_quota_limits_parallel_tasks(env):
    """P06-108: a workflow-level cap bounds one DAG's parallel tasks."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_workflow": 1})
    steps = [{"id": f"u{i}", "capability": "uao.builtin.uppercase", "operation": "transform",
              "input": {"text": str(i)}} for i in range(3)]
    wf_id = submit(env, steps)
    env.tick(2)
    assert env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id"
        " WHERE x.workflow_id=? AND d.state IN ('QUEUED','LEASED')",
        (wf_id,)) == 1
    assert drive(env, nid, node, wf_id)["status"] == "SUCCEEDED"
    env.cp.set_quotas(env.admin, "acme", {})


def test_zero_workflow_quota_blocks_then_releases(env):
    """P06-108: zero is a valid hard stop, not the same as a missing quota."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_workflow": 0})
    wf_id = submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform"}])
    env.tick(3)
    assert env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id WHERE x.workflow_id=?",
        (wf_id,)) == 0
    env.cp.set_quotas(env.admin, "acme", {})
    env.tick(2)
    assert env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id WHERE x.workflow_id=?",
        (wf_id,)) == 1
    assert drive(env, nid, node, wf_id)["status"] == "SUCCEEDED"


def test_quota_values_reject_negative_or_non_integer_values(env):
    """P06-108: malformed limits are rejected instead of becoming permissive quotas."""
    for bad in (-1, True, "3", 1.5):
        with pytest.raises(DistError):
            env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_workflow": bad})


def _race_two_coordinators_on_capability_quota(env, monkeypatch, admits) -> tuple[int, list[bool]]:
    return _race_two_coordinators(env, monkeypatch, {"max_inflight_tasks_per_capability": 1},
                                  "_capability_admits", admits,
                                  lambda args, result: (args[1] == "uao.builtin.uppercase", result))


def _race_two_coordinators_on_tenant_quota(env, monkeypatch, remaining) -> tuple[int, list[bool]]:
    return _race_two_coordinators(env, monkeypatch, {"max_inflight_tasks": 1},
                                  "_tenant_remaining", remaining,
                                  lambda args, result: (args[0] == "acme", result > 0))


def _race_two_coordinators(env, monkeypatch, quotas: dict, seam: str, impl, classify) -> tuple[int, list[bool]]:
    """Run two real coordinators, each owning one partition, into the same admission.

    ``seam`` names the Coordinator admission method and ``impl`` is the implementation
    under test. A barrier placed *before* it (and therefore before the PostgreSQL
    advisory lock) proves both coordinators actually reached admission concurrently;
    the test fails loudly if either never arrives instead of passing vacuously.
    ``classify(args, result)`` returns ``(is_contended_call, admitted)``.
    """
    env.cp.set_quotas(env.admin, "acme", quotas)

    # Pin two workflow IDs to two different partitions. Without this, both workflows
    # can hash to the same partition and only one coordinator would be involved.
    def wf_id_on_partition(pid: int) -> str:
        for i in range(10_000):
            candidate = f"wf_race_{pid}_{uuid.uuid4().hex[:6]}_{i}"
            if partition_for(candidate, env.config.partitions) == pid:
                return candidate
        raise AssertionError(f"no workflow id maps to partition {pid}")

    parts = sorted({partition_for(f"wf_race_x_{i}", env.config.partitions) for i in range(20)})[:2]
    assert len(parts) == 2
    wf_ids = [wf_id_on_partition(pid) for pid in parts]
    chosen = iter(wf_ids)
    original_new_id = control_module.new_id

    def pinned_new_id(prefix: str) -> str:
        return next(chosen) if prefix == "wf" else original_new_id(prefix)

    monkeypatch.setattr(control_module, "new_id", pinned_new_id)
    try:
        submitted = [
            submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform",
                          "input": {"text": "race"}}])
            for _ in range(2)
        ]
    finally:
        monkeypatch.setattr(control_module, "new_id", original_new_id)
    assert submitted == wf_ids

    # Give each coordinator one partition without running rebalance. process_partition_once
    # then exercises the real fenced transaction and admission path directly.
    coords = [env.coordinator("A"), env.coordinator("B")]
    lease_until = time.time() + 60
    for coord, pid in zip(coords, parts):
        env.store.execute(
            "UPDATE uao_partitions SET owner_id=?, epoch=1, lease_until=? WHERE partition_id=?",
            (coord.replica_id, lease_until, pid),
        )
        coord.owned[pid] = 1
        coord.local_deadline[pid] = time.monotonic() + 60

    arrived = threading.Barrier(2, timeout=10)
    decisions: list[bool] = []
    lock = threading.Lock()

    def gated(self, tx, *args):
        contended, _ = classify(args, 1)
        if contended:
            arrived.wait()  # BrokenBarrierError -> the other coordinator never attempted admission
        result = impl(self, tx, *args)
        if contended:
            with lock:
                decisions.append(classify(args, result)[1])
        return result

    monkeypatch.setattr(Coordinator, seam, gated)
    start = threading.Barrier(2)
    errors: list[BaseException] = []

    def run(coord, pid: int) -> None:
        try:
            start.wait(timeout=5)
            coord.process_partition_once(pid)
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(coord, pid)) for coord, pid in zip(coords, parts)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not errors, errors
    assert all(not thread.is_alive() for thread in threads)

    inflight = env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks t ON t.task_id=d.task_id"
        " WHERE d.tenant_id='acme' AND d.state IN ('QUEUED','LEASED')"
        " AND t.workflow_id IN (?,?)",
        tuple(wf_ids),
    )
    return inflight, decisions


def test_capability_inflight_quota_is_atomic_across_postgres_coordinators(env, monkeypatch):
    """P06-108: two coordinators must not both pass a check-then-enqueue race."""
    if env.store.dialect != "postgresql":
        pytest.skip("multi-coordinator quota race needs PostgreSQL row locking semantics")
    inflight, decisions = _race_two_coordinators_on_capability_quota(
        env, monkeypatch, Coordinator._capability_admits)
    assert len(decisions) == 2              # both coordinators really attempted admission
    assert sorted(decisions) == [False, True]
    assert inflight == 1


def test_capability_race_harness_detects_unserialised_admission(env, monkeypatch):
    """Control for the race test: without the advisory lock the same harness admits twice.

    This proves the race test above is sensitive to the defect it guards against.
    """
    if env.store.dialect != "postgresql":
        pytest.skip("multi-coordinator quota race needs PostgreSQL row locking semantics")

    def unlocked_admits(self, tx, tenant_id, capability_id, limit):
        return int(tx.scalar(
            "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id"
            " WHERE d.tenant_id=? AND d.state IN ('QUEUED','LEASED') AND x.capability_id=?",
            (tenant_id, capability_id))) < limit

    inflight, decisions = _race_two_coordinators_on_capability_quota(env, monkeypatch, unlocked_admits)
    assert decisions == [True, True]
    assert inflight == 2


def test_tenant_inflight_quota_is_atomic_across_postgres_coordinators(env, monkeypatch):
    """P06-108: tenant-wide max_inflight_tasks holds when two coordinators admit concurrently."""
    if env.store.dialect != "postgresql":
        pytest.skip("multi-coordinator quota race needs PostgreSQL row locking semantics")
    inflight, decisions = _race_two_coordinators_on_tenant_quota(env, monkeypatch, Coordinator._tenant_remaining)
    assert len(decisions) == 2              # both coordinators really attempted admission
    assert sorted(decisions) == [False, True]
    assert inflight == 1


def test_tenant_race_harness_detects_unserialised_admission(env, monkeypatch):
    """Control: the pre-fix algorithm (count without the tenant lock) admits twice in the same harness."""
    if env.store.dialect != "postgresql":
        pytest.skip("multi-coordinator quota race needs PostgreSQL row locking semantics")

    def unlocked_remaining(self, tx, tenant_id, limit):
        return limit - int(tx.scalar(
            "SELECT COUNT(*) FROM uao_dispatch WHERE tenant_id=? AND state IN ('QUEUED','LEASED')", (tenant_id,)))

    inflight, decisions = _race_two_coordinators_on_tenant_quota(env, monkeypatch, unlocked_remaining)
    assert decisions == [True, True]
    assert inflight == 2


def test_no_tenant_lock_is_taken_without_a_tenant_quota(env, monkeypatch):
    """P06-108: tenants without max_inflight_tasks are not serialised by the tenant lock."""
    env.coordinator("A")
    calls: list[str] = []
    original = Coordinator._tenant_remaining

    def spy(self, tx, tenant_id, limit):
        calls.append(tenant_id)
        return original(self, tx, tenant_id, limit)

    monkeypatch.setattr(Coordinator, "_tenant_remaining", spy)
    # Transaction-scoped advisory locks are released at commit, so pg_locks must be
    # sampled *inside* the admitting transaction. _enqueue runs in that transaction
    # after admission; single-bigint advisory keys (the tenant lock) have objsubid=1,
    # two-int keys (the tenant+capability lock) have objsubid=2.
    held: list[int] = []
    original_enqueue = Coordinator._enqueue

    def probe(self, tx, *args, **kwargs):
        if env.store.dialect == "postgresql":
            held.append(int(tx.scalar("SELECT COUNT(*) FROM pg_locks WHERE locktype='advisory'"
                                      " AND objsubid=1 AND pid=pg_backend_pid() AND granted")))
        return original_enqueue(self, tx, *args, **kwargs)

    monkeypatch.setattr(Coordinator, "_enqueue", probe)
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_workflow": 5})
    wf_id = submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform"}])
    env.tick(2)
    assert _dispatched(env, wf_id) == 1
    assert calls == []                       # no tenant-wide admission path, so no tenant lock
    if env.store.dialect == "postgresql":
        assert held and all(n == 0 for n in held)   # sampled inside the admitting transaction
    held.clear()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks": 5})
    submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform"}])
    env.tick(2)
    assert calls and set(calls) == {"acme"}
    if env.store.dialect == "postgresql":
        assert held and all(n == 1 for n in held)   # the same probe does see the tenant lock
    env.cp.set_quotas(env.admin, "acme", {})


@pytest.mark.parametrize("stored", [
    '{"max_inflight_tasks": "3"}', '{"max_inflight_tasks": true}', '{"max_inflight_tasks": 1.5}',
    '{"max_inflight_tasks": -1}', '{"max_inflight_tasks_per_capability": "2"}',
    '{"max_inflight_tasks_per_workflow": false}', '[1, 2]', '{not json',
])
def test_invalid_stored_quota_fails_closed_at_admission(env, stored):
    """P06-108: quotas stored before validate_quotas existed are enforced as 0, never coerced or ignored."""
    env.coordinator("A")
    wf_id = submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform"}])
    env.store.execute("UPDATE uao_tenants SET quotas_json=? WHERE tenant_id='acme'", (stored,))
    env.tick(3)
    assert _dispatched(env, wf_id) == 0
    env.cp.set_quotas(env.admin, "acme", {})   # a valid rewrite restores admission
    env.tick(3)
    assert _dispatched(env, wf_id) == 1


def test_invalid_stored_active_workflow_quota_fails_closed_at_submit(env):
    """P06-108: a malformed stored max_active_workflows rejects submissions instead of int()-coercing."""
    env.store.execute("UPDATE uao_tenants SET quotas_json=? WHERE tenant_id='acme'",
                      ('{"max_active_workflows": "100"}',))
    with pytest.raises(Overloaded):
        submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform"}])
    env.cp.set_quotas(env.admin, "acme", {})
    submit(env, [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform"}])


def test_stored_quotas_normalisation():
    from uao.distributed.control import stored_quotas
    assert stored_quotas("t", None) == {}
    assert stored_quotas("t", "") == {}
    assert stored_quotas("t", "null") == {}
    assert stored_quotas("t", '{"max_inflight_tasks": 0, "other": "x"}') == {"max_inflight_tasks": 0, "other": "x"}
    assert stored_quotas("t", '{"max_inflight_tasks": null}') == {}
    assert stored_quotas("t", {"max_inflight_tasks": 4}) == {"max_inflight_tasks": 4}
    assert stored_quotas("t", '{"max_inflight_tasks": "4"}') == {"max_inflight_tasks": 0}
    closed = stored_quotas("t", "{broken")
    assert closed and set(closed.values()) == {0}


def test_lowered_tenant_quota_below_inflight_blocks_new_admissions(env):
    """P06-108: lowering max_inflight_tasks below the current in-flight count is back-pressure, not unlimited."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks": 3})
    one = [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "x"}}]
    first = [submit(env, one) for _ in range(3)]
    env.tick(2)
    assert sum(_dispatched(env, w) for w in first) == 3
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks": 1})   # now 3 in flight > limit 1
    late = submit(env, one)
    env.tick(3)
    assert _dispatched(env, late) == 0
    for w in first:
        assert drive(env, nid, node, w)["status"] == "SUCCEEDED"
    assert drive(env, nid, node, late)["status"] == "SUCCEEDED"   # admitted once capacity really frees up
    env.cp.set_quotas(env.admin, "acme", {})


def test_tenant_workflow_and_capability_quotas_compose(env):
    """P06-108: all three in-flight limits apply together; the tightest one wins."""
    env.coordinator("A")
    nid, node = env.node(slots=8)
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks": 3, "max_inflight_tasks_per_workflow": 2,
                                          "max_inflight_tasks_per_capability": 2})
    wide = [{"id": f"u{i}", "capability": "uao.builtin.uppercase", "operation": "transform",
             "input": {"text": str(i)}} for i in range(3)]
    mixed = [{"id": f"n{i}", "capability": "uao.builtin.text-normalizer", "operation": "normalize",
              "input": {"text": f" {i} "}} for i in range(3)]
    a, b = submit(env, wide), submit(env, mixed)
    env.tick(3)
    total = env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE tenant_id='acme'"
                             " AND state IN ('QUEUED','LEASED')")
    assert total == 3                                           # tenant limit
    assert _inflight_for(env, "uao.builtin.uppercase") <= 2     # capability limit
    assert _inflight_for(env, "uao.builtin.text-normalizer") <= 2
    assert _dispatched(env, a) <= 2 and _dispatched(env, b) <= 2  # workflow limit
    assert drive(env, nid, node, a)["status"] == "SUCCEEDED"
    assert drive(env, nid, node, b)["status"] == "SUCCEEDED"
    env.cp.set_quotas(env.admin, "acme", {})


def _inflight_for(env, capability: str) -> int:
    return env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks t ON t.task_id=d.task_id"
        " WHERE d.tenant_id='acme' AND d.state IN ('QUEUED','LEASED') AND t.capability_id=?", (capability,))


def _dispatched(env, wf_id: str) -> int:
    return env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE task_id IN"
                            " (SELECT task_id FROM uao_tasks WHERE workflow_id=?)", (wf_id,))


def test_workflow_quota_does_not_block_other_workflows(env):
    """P06-108: a workflow at its own in-flight limit does not stall another workflow."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_workflow": 1})
    wide = [{"id": f"u{i}", "capability": "uao.builtin.uppercase", "operation": "transform",
             "input": {"text": str(i)}} for i in range(3)]
    big = submit(env, wide)
    env.tick(2)
    small = submit(env, [{"id": "s", "capability": "uao.builtin.uppercase", "operation": "transform",
                          "input": {"text": "s"}}])
    env.tick(2)
    inflight_big = env.store.scalar(
        "SELECT COUNT(*) FROM uao_dispatch d JOIN uao_tasks x ON x.task_id=d.task_id"
        " WHERE x.workflow_id=? AND d.state IN ('QUEUED','LEASED')", (big,))
    assert inflight_big == 1                 # the big DAG is held at its limit
    assert _dispatched(env, small) == 1      # ...while the other workflow is admitted
    assert drive(env, nid, node, small)["status"] == "SUCCEEDED"
    assert drive(env, nid, node, big)["status"] == "SUCCEEDED"
    env.cp.set_quotas(env.admin, "acme", {})


def test_capability_quota_releases_after_lease_expiry_and_reclaim(env):
    """P06-108: a lost lease frees the slot; the reclaimed retry is re-admitted under the same limit."""
    env.coordinator("A")
    n1, p1 = env.node()
    n2, p2 = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_capability": 1})
    one = [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "x"}}]
    wf1, wf2 = submit(env, one), submit(env, one)
    env.tick(2)
    assert _inflight_for(env, "uao.builtin.uppercase") == 1
    [item] = env.cp.claim(p1, n1, 1)
    # node 1 dies: its lease expires and the coordinator reclaims the dispatch
    env.store.execute("UPDATE uao_dispatch SET lease_until=0 WHERE dispatch_id=?", (item["dispatch_id"],))
    env.tick(1)
    assert env.store.scalar("SELECT state FROM uao_dispatch WHERE dispatch_id=?",
                            (item["dispatch_id"],)) == "EXPIRED"
    for _ in range(4):                       # the limit holds across reclaim/retry ticks
        env.tick(1)
        assert _inflight_for(env, "uao.builtin.uppercase") <= 1
    assert _inflight_for(env, "uao.builtin.uppercase") == 1   # capacity was re-used, not leaked
    for wf_id in (wf1, wf2):
        assert drive(env, n2, p2, wf_id)["status"] == "SUCCEEDED"
    assert _inflight_for(env, "uao.builtin.uppercase") == 0
    env.cp.set_quotas(env.admin, "acme", {})


def test_capability_quota_holds_across_retries(env):
    """P06-108: retries re-enter admission and never exceed the capability limit."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_capability": 1})
    failing = [{"id": "f", "capability": "uao.builtin.failing-tool", "operation": "fail", "max_attempts": 2}]
    # 2 attempts x 2 workflows = 4 consecutive failures, below the circuit-breaker
    # threshold (5), so only the quota governs admission here.
    wfs = [submit(env, failing), submit(env, failing)]
    peak = 0
    for _ in range(400):
        env.tick()
        peak = max(peak, _inflight_for(env, "uao.builtin.failing-tool"))
        if all(wf(env, w)["status"] in ("FAILED", "SUCCEEDED") for w in wfs):
            break
        run_inline(env, nid, node)
        peak = max(peak, _inflight_for(env, "uao.builtin.failing-tool"))
        time.sleep(0.005)
    assert peak == 1
    states = [wf(env, w) for w in wfs]
    assert [s["status"] for s in states] == ["FAILED", "FAILED"]
    attempts = env.store.scalar(
        "SELECT COUNT(*) FROM uao_attempts a JOIN uao_tasks t ON t.task_id=a.task_id WHERE t.workflow_id IN (?,?)",
        tuple(wfs))
    assert attempts == 4                     # 2 attempts each, all admitted one at a time
    env.cp.set_quotas(env.admin, "acme", {})


def test_capability_quota_releases_after_cancel(env):
    """P06-108: cancellation releases in-flight capacity for the next workflow."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_capability": 1})
    one = [{"id": "u", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "x"}}]
    wf1, wf2 = submit(env, one), submit(env, one)
    env.tick(2)

    def dispatched(wf_id: str) -> int:
        return env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE task_id IN"
                                " (SELECT task_id FROM uao_tasks WHERE workflow_id=?)", (wf_id,))

    active, waiting = (wf1, wf2) if dispatched(wf1) else (wf2, wf1)
    assert dispatched(active) == 1 and dispatched(waiting) == 0
    env.cp.command(env.admin, active, "cancel")
    env.tick(2)
    assert dispatched(waiting) == 1
    assert drive(env, nid, node, waiting)["status"] == "SUCCEEDED"


def test_capability_quota_releases_after_terminal_failure(env):
    """P06-108: a failed attempt that reaches terminal state frees the capability slot."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks_per_capability": 1})
    failing = [{"id": "f", "capability": "uao.builtin.failing-tool", "operation": "fail", "max_attempts": 1}]
    wf1, wf2 = submit(env, failing), submit(env, failing)
    env.tick(2)

    def dispatched(wf_id: str) -> int:
        return env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE task_id IN"
                                " (SELECT task_id FROM uao_tasks WHERE workflow_id=?)", (wf_id,))

    first = wf1 if dispatched(wf1) else wf2
    second = wf2 if first == wf1 else wf1
    assert dispatched(first) == 1 and dispatched(second) == 0
    assert drive(env, nid, node, first)["status"] == "FAILED"
    env.tick(2)
    assert dispatched(second) == 1
    assert drive(env, nid, node, second)["status"] == "FAILED"


def test_tenant_isolation_and_role_checks(env):
    env.cp.create_tenant(env.admin, "beta", "Beta")
    wf_id = submit(env, TWO_STEPS)
    beta_admin = env.user("beta", ["admin"])
    beta_sub = env.user("beta", ["submitter"])
    viewer = env.user("acme", ["viewer"])
    with pytest.raises(NotFound):
        env.cp.get_workflow(beta_admin, wf_id)
    assert env.cp.list_workflows(beta_admin) == []
    with pytest.raises(Forbidden):
        env.cp.submit_workflow(beta_sub, {"goal": "g", "tenant_id": "acme", "steps": TWO_STEPS})
    with pytest.raises(Forbidden):
        env.cp.submit_workflow(viewer, {"goal": "g", "steps": TWO_STEPS})
    with pytest.raises(Forbidden):
        env.cp.create_tenant(beta_admin, "gamma", "G")
    with pytest.raises(Forbidden):
        env.cp.create_principal(beta_admin, tenant_id="acme", name="x", roles=["admin"])
    with pytest.raises(NotFound):
        env.cp.command(beta_admin, wf_id, "cancel")
    with pytest.raises(DistError):
        env.cp.create_principal(env.admin, tenant_id="acme", name="x", roles=["node"])


def test_invalid_plans_rejected(env):
    bad = [
        [{"id": "a", "capability": "nope", "operation": "x"}],
        [{"id": "a", "capability": "uao.builtin.uppercase", "operation": "transform", "depends_on": ["b"]},
         {"id": "b", "capability": "uao.builtin.uppercase", "operation": "transform", "depends_on": ["a"]}],
        [{"id": "a", "capability": "uao.builtin.uppercase", "operation": "missing"}],
        [{"id": "a", "capability": "uao.builtin.uppercase", "operation": "transform", "offline_policy": "yolo"}],
    ]
    for steps in bad:
        with pytest.raises(DistError):
            submit(env, steps)


def test_submission_idempotency_key(env):
    r1 = env.cp.submit_workflow(env.admin, {"goal": "g", "tenant_id": "acme", "steps": TWO_STEPS,
                                            "idempotency_key": "order-42"})
    r2 = env.cp.submit_workflow(env.admin, {"goal": "g", "tenant_id": "acme", "steps": TWO_STEPS,
                                            "idempotency_key": "order-42"})
    assert r1["workflow_id"] == r2["workflow_id"] and r2["duplicate"] is True


# ---------------------------------------------------------------------------- nodes
def test_node_drain_deregister_and_lost(env):
    env.coordinator("A")
    env.tick()
    nid, node = env.node()
    submit(env, TWO_STEPS[:1])
    env.tick()
    env.cp.node_admin(env.admin, nid, "drain", reason="upgrade")
    assert env.cp.claim(node, nid, 4) == []
    assert env.cp.heartbeat(node, nid, [])["status"] == "DRAINING"
    env.cp.node_admin(env.admin, nid, "undrain")
    [item] = env.cp.claim(node, nid, 4)
    with pytest.raises(Conflict):
        env.cp.node_admin(env.admin, nid, "deregister")
    env.cp.report(node, nid, {"dispatch_id": item["dispatch_id"], "lease_token": item["lease_token"],
                              "kind": "result", "payload": {"output": {}}})
    env.tick()
    env.cp.node_admin(env.admin, nid, "deregister")
    with pytest.raises(Exception):
        env.cp.claim(env.cp.authenticate("bogus"), nid, 1)
    n2, p2 = env.node()
    env.store.execute("UPDATE uao_nodes SET last_heartbeat=0 WHERE node_id=?", (n2,))
    env.tick()
    assert {n["node_id"]: n["status"] for n in env.cp.list_nodes(env.admin)}[n2] == "LOST"
    history = [h["type"] for h in env.cp.node_history(env.admin, nid)]
    assert history == ["registered", "drain", "undrain", "deregister"]


# ---------------------------------------------------------------------------- outbox / inbox / audit / backup
def test_outbox_ordering_retry_and_dead_letter(env):
    received: list[dict] = []
    failures = {"left": 2}

    def flaky(msg):
        if failures["left"] > 0:
            failures["left"] -= 1
            raise RuntimeError("sink down")
        received.append(msg)

    c = env.coordinator("A")
    c.publisher = OutboxPublisher([flaky], max_attempts=3)
    nid, node = env.node()
    wf_id = submit(env, TWO_STEPS)
    drive(env, nid, node, wf_id)
    deadline = time.time() + 10
    while time.time() < deadline and env.store.scalar(
            "SELECT COUNT(*) FROM uao_outbox WHERE published_at IS NULL AND dead=0"):
        env.tick()
        time.sleep(0.05)
    mine = [m for m in received if m["ordering_key"] == wf_id]
    assert [m["topic"] for m in mine] == ["workflow.submitted", "task.succeeded", "task.succeeded",
                                          "workflow.succeeded"]
    assert [m["seq"] for m in mine] == sorted(m["seq"] for m in mine)

    def broken(msg):
        raise RuntimeError("permanent")

    c.publisher = OutboxPublisher([broken], max_attempts=2)
    submit(env, TWO_STEPS)
    deadline = time.time() + 10
    while time.time() < deadline and not env.store.scalar("SELECT COUNT(*) FROM uao_dead_letters"):
        env.tick()
        time.sleep(0.05)
    [dl] = env.cp.dead_letters(env.admin)
    assert dl["attempts"] == 2
    c.publisher = OutboxPublisher([lambda m: received.append(m)])
    env.cp.replay_dead_letter(env.admin, dl["id"])
    env.tick(2)
    assert any(m["message_id"] == dl["message_id"] for m in received)


def test_inbox_deduplicates(env):
    assert env.cp.receive_event(env.admin, "erp", "m-1", {"a": 1})["duplicate"] is False
    assert env.cp.receive_event(env.admin, "erp", "m-1", {"a": 1})["duplicate"] is True


def test_audit_chain_detects_tampering(env):
    submit(env, TWO_STEPS)
    result = verify_chain(env.store)
    assert result["ok"] and result["records"] >= 3
    env.store.execute("UPDATE uao_audit_chain SET actor='mallory' WHERE seq=2")
    broken = verify_chain(env.store)
    assert broken == {"ok": False, "records": 1, "broken_at_seq": 2}


def test_backup_restore_roundtrip(env, tmp_path, store_kind):
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, TWO_STEPS)
    drive(env, nid, node, wf_id)
    info = backup(env.store, str(tmp_path / "b.jsonl.gz"))
    assert info["rows"] > 20
    from harness import new_store_url

    target_kind = "sqlite" if store_kind == "postgresql" else store_kind
    target = SqlStore(new_store_url(target_kind, tmp_path / "restore"))
    (tmp_path / "restore").mkdir(exist_ok=True)
    res = restore(target, str(tmp_path / "b.jsonl.gz"))
    assert res["restored_rows"] == info["rows"]
    from uao.distributed.control import ControlPlane

    cp2 = ControlPlane(target, env.config)
    cp2.bootstrap()
    assert cp2.get_workflow(env.admin, wf_id)["status"] == "SUCCEEDED"
    assert verify_chain(target)["ok"]
    with pytest.raises(ValueError, match="not empty"):
        restore(target, str(tmp_path / "b.jsonl.gz"))
    target.close()
