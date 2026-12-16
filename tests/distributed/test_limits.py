"""UAO-P06-108: hard limits for tenants, workflows, tasks, capabilities and nodes, and loop prevention.

Each test names the dimension it covers. Work above a limit is either rejected at
submit (``LimitExceeded``, HTTP 422 / ``Overloaded``, HTTP 429 for capacity) or held
back / failed deterministically at runtime; nothing may loop without bound.
"""

from __future__ import annotations

import pytest

from inproc import Env
from test_core_inproc import TWO_STEPS, _effect_capability, drive, submit, task, wf
from uao.distributed.common import DistError, Overloaded
from uao.distributed.coordinator import _budget_numbers
from uao.distributed.limits import (MAX_ATTEMPTS, MAX_STEPS_PER_WORKFLOW, LimitExceeded, fits, node_capacity,
                                    workflow_limits)

UP = {"capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "x"}}


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    yield e
    e.close()


def _step(sid: str = "u", **extra) -> dict:
    return {"id": sid, **UP, **extra}


def _queued(env: Env, wf_id: str) -> int:
    return env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE task_id IN"
                            " (SELECT task_id FROM uao_tasks WHERE workflow_id=?)", (wf_id,))


# ------------------------------------------------------------------ task-level limits (submit)
@pytest.mark.parametrize("field,value,error", [
    ("max_attempts", 0, LimitExceeded), ("max_attempts", MAX_ATTEMPTS + 1, LimitExceeded),
    ("max_attempts", "3", DistError), ("max_attempts", True, DistError), ("max_attempts", 2.5, DistError),
    ("timeout_seconds", 0, LimitExceeded), ("timeout_seconds", 86_401, LimitExceeded),
    ("timeout_seconds", "30", DistError),
    ("deadline_seconds", 0, LimitExceeded), ("deadline_seconds", -1, LimitExceeded),
    ("deadline_seconds", float("inf"), DistError), ("deadline_seconds", 31 * 86_400, LimitExceeded),
    ("resources", {"cost": -1}, LimitExceeded), ("resources", {"cost": "1"}, DistError),
    ("resources", {"cost": float("nan")}, DistError), ("resources", {"cpu": -0.5}, LimitExceeded),
    ("resources", {"cpu": 2048}, LimitExceeded), ("resources", {"memory_mb": 1.5}, DistError),
    ("resources", [1], DistError),
])
def test_task_limits_are_rejected_at_submit(env, field, value, error):
    """Task dimension: out-of-range or malformed limits are rejected before anything is stored."""
    with pytest.raises(error):
        submit(env, [_step(**{field: value})])
    assert env.store.scalar("SELECT COUNT(*) FROM uao_workflows") == 0


def test_task_limits_at_the_boundary_are_accepted(env):
    wf_id = submit(env, [_step(max_attempts=MAX_ATTEMPTS, timeout_seconds=86_400, deadline_seconds=60,
                               resources={"cost": 0, "cpu": 0.5, "memory_mb": 64})])
    t = task(env, wf_id, "u")
    assert t["max_attempts"] == MAX_ATTEMPTS


def test_limit_exceeded_is_a_permanent_client_error():
    assert LimitExceeded.status == 422 and issubclass(LimitExceeded, DistError)


# ------------------------------------------------------------------ workflow-level limits (submit)
@pytest.mark.parametrize("extra,error", [
    ({"budget": {"max_cost": -1}}, LimitExceeded), ({"budget": {"max_cost": "10"}}, DistError),
    ({"budget": "cheap"}, DistError), ({"deadline_seconds": 0}, LimitExceeded),
    ({"deadline_seconds": "60"}, DistError),
])
def test_workflow_limits_are_rejected_at_submit(env, extra, error):
    with pytest.raises(error):
        submit(env, [_step()], **extra)


def test_platform_step_cap(env):
    """Workflow dimension: more than MAX_STEPS_PER_WORKFLOW steps is rejected as a limit, not stored."""
    steps = [_step(f"s{i}") for i in range(MAX_STEPS_PER_WORKFLOW + 1)]
    with pytest.raises(LimitExceeded):
        submit(env, steps)
    assert env.store.scalar("SELECT COUNT(*) FROM uao_tasks") == 0


# ------------------------------------------------------------------ tenant-level limits
def test_tenant_max_steps_per_workflow(env):
    """Tenant dimension: a tenant can cap DAG size below the platform cap."""
    env.cp.set_quotas(env.admin, "acme", {"max_steps_per_workflow": 2})
    submit(env, [_step("a"), _step("b")])
    with pytest.raises(LimitExceeded) as exc:
        submit(env, [_step("a"), _step("b"), _step("c")])
    assert exc.value.detail["quota"] == "max_steps_per_workflow"
    env.cp.set_quotas(env.admin, "acme", {})


def test_tenant_cost_cap_per_workflow_is_inherited_and_enforced(env):
    """Tenant budget: workflows inherit the tenant's cost cap and cannot ask for more."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_cost_per_workflow": 1})
    with pytest.raises(LimitExceeded) as exc:
        submit(env, TWO_STEPS, budget={"max_cost": 5})
    assert exc.value.detail["quota"] == "max_cost_per_workflow"
    inherited = submit(env, TWO_STEPS)                  # no budget given -> inherits max_cost=1
    assert wf(env, inherited)["budget"]["max_cost"] == 1
    state = drive(env, nid, node, inherited)
    assert state["status"] == "FAILED" and task(env, inherited, "b")["error"]["code"] == "BUDGET_EXCEEDED"
    ok = submit(env, TWO_STEPS, budget={"max_cost": 1}, )
    assert wf(env, ok)["budget"]["max_cost"] == 1
    env.cp.set_quotas(env.admin, "acme", {})


@pytest.mark.parametrize("bad", [-1, "1", True, float("nan"), float("inf")])
def test_tenant_cost_cap_quota_is_validated(env, bad):
    with pytest.raises(DistError):
        env.cp.set_quotas(env.admin, "acme", {"max_cost_per_workflow": bad})


def test_workflow_limits_helper_without_quotas():
    assert workflow_limits({}, {}, 3) == {"budget": {}, "deadline_seconds": None}


# ------------------------------------------------------------------ budget at runtime
def test_negative_cost_cannot_refund_a_stored_budget(env):
    """Workflow budget: a legacy negative task cost (stored before validation) is not a refund."""
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, TWO_STEPS, budget={"max_cost": 1})
    env.store.execute("UPDATE uao_tasks SET resources_json=? WHERE workflow_id=?", ('{"cost": -100}', wf_id))
    state = drive(env, nid, node, wf_id)
    assert state["status"] == "FAILED"
    assert task(env, wf_id, "a")["error"]["code"] == "BUDGET_EXCEEDED"


def test_malformed_stored_budget_fails_closed_without_breaking_the_tick(env):
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, [_step()], budget={"max_cost": 5})
    env.store.execute("UPDATE uao_workflows SET budget_json=? WHERE workflow_id=?", ('{"max_cost": "lots"}', wf_id))
    other = submit(env, [_step()])                      # unaffected workflow keeps running in the same tick
    state = drive(env, nid, node, wf_id)
    assert state["status"] == "FAILED" and task(env, wf_id, "u")["error"]["code"] == "BUDGET_EXCEEDED"
    assert drive(env, nid, node, other)["status"] == "SUCCEEDED"


def test_budget_numbers_fail_closed():
    assert _budget_numbers({"cost": 2}, {"max_cost": 5}) == (2.0, 5.0)
    assert _budget_numbers({}, {}) == (1.0, None)
    assert _budget_numbers({"cost": -1}, {"max_cost": 5})[0] == float("inf")
    assert _budget_numbers({"cost": "x"}, {}) == (1.0, None)
    assert _budget_numbers({"cost": 1}, {"max_cost": "x"}) == (1.0, 0.0)
    assert _budget_numbers({"cost": 1}, ["x"]) == (1.0, 0.0)


# ------------------------------------------------------------------ node CPU/RAM
def test_node_capacity_and_fit_helpers():
    assert node_capacity({"cpus": 4}) == {"cpu": 4.0}
    assert node_capacity({"cpu": 2, "cpus": 8, "memory_mb": 1024}) == {"cpu": 2.0, "memory_mb": 1024.0}
    assert node_capacity({"cpu": -1, "memory_mb": "lots"}) == {}
    assert fits({"cpu": 1}, {"cpu": 2}, {"cpu": 1})
    assert not fits({"cpu": 1.5}, {"cpu": 2}, {"cpu": 1})
    assert not fits({"memory_mb": 1}, {"cpu": 2}, {})       # undeclared dimension does not fit
    assert fits({}, {}, {})


def test_node_cpu_reservation_limits_concurrent_claims(env):
    """Node dimension: free slots are not enough; the CPU a dispatch reserves must fit the node."""
    env.coordinator("A")
    nid, node = env.node(slots=8, resources={"cpu": 2, "memory_mb": 4096})
    wfs = [submit(env, [_step(resources={"cpu": 1, "memory_mb": 512})]) for _ in range(3)]
    env.tick(2)
    first = env.cp.claim(node, nid, 8)
    assert len(first) == 2                               # 2 x 1 cpu fills the node; slots would allow 8
    assert env.cp.claim(node, nid, 8) == []              # still full while both leases are held
    env.cp.report(node, nid, {"dispatch_id": first[0]["dispatch_id"], "lease_token": first[0]["lease_token"],
                              "kind": "result", "payload": {"output": {"text": "X"}}})
    env.tick(2)                                          # the coordinator applies the report and closes the lease
    assert len(env.cp.claim(node, nid, 8)) == 1          # a finished lease frees its reservation
    assert sum(_queued(env, w) for w in wfs) == 3


def test_node_memory_reservation_and_unplaceable_demand(env):
    env.coordinator("A")
    small, p_small = env.node(slots=4, resources={"cpu": 8, "memory_mb": 256})
    nocap, p_nocap = env.node(slots=4, resources={})
    big = submit(env, [_step(resources={"memory_mb": 1024})])
    env.tick(2)
    assert env.cp.claim(p_small, small, 4) == []          # does not fit 256 MiB
    assert env.cp.claim(p_nocap, nocap, 4) == []          # undeclared memory: fail closed
    large, p_large = env.node(slots=1, resources={"cpu": 1, "memory_mb": 2048})
    [item] = env.cp.claim(p_large, large, 1)
    assert item["workflow_id"] == big


def test_tasks_without_resource_demand_still_use_slots_only(env):
    env.coordinator("A")
    nid, node = env.node(slots=3, resources={})
    for _ in range(4):
        submit(env, [_step()])
    env.tick(2)
    assert len(env.cp.claim(node, nid, 8)) == 3


# ------------------------------------------------------------------ unbounded loops
def test_dependency_cycles_and_self_dependencies_are_rejected(env):
    with pytest.raises(DistError):
        submit(env, [_step("a", depends_on=["b"]), _step("b", depends_on=["a"])])
    with pytest.raises(DistError):
        submit(env, [_step("a", depends_on=["a"])])


def test_retry_loop_is_bounded_by_max_attempts(env):
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, [{"id": "f", "capability": "uao.builtin.failing-tool", "operation": "fail",
                          "max_attempts": 4}])
    state = drive(env, nid, node, wf_id)
    assert state["status"] == "FAILED" and task(env, wf_id, "f")["attempt"] == 4


def _expire_all(env: Env) -> None:
    env.store.execute("UPDATE uao_dispatch SET lease_until=0 WHERE state='LEASED'")


def test_lease_loss_loop_on_idempotent_task_is_bounded(env):
    env.coordinator("A")
    nid, node = env.node()
    wf_id = submit(env, [_step(max_attempts=1)])
    for _ in range(40):
        env.tick(2)
        env.cp.claim(node, nid, 1)
        _expire_all(env)
        if wf(env, wf_id)["status"] == "FAILED":
            break
    assert task(env, wf_id, "u")["error"]["code"] == "TOO_MANY_LEASE_LOSSES"
    assert task(env, wf_id, "u")["attempt"] <= 1 + 5


def test_lease_loss_loop_on_non_idempotent_task_with_absent_effect_is_bounded(env):
    """A non-idempotent task whose effect never began used to be retried forever on repeated lease loss."""
    _effect_capability(env, "test.effect.loop", reconcile=True)
    env.coordinator("A")
    env.tick()
    nid, node = env.node()
    wf_id = submit(env, [{"id": "pay", "capability": "test.effect.loop", "operation": "post", "input": {},
                          "max_attempts": 1}])
    for _ in range(40):
        env.tick(2)
        env.cp.claim(node, nid, 1)                       # claimed but effect_begin never called (ABSENT)
        _expire_all(env)
        if wf(env, wf_id)["status"] == "FAILED":
            break
    t = task(env, wf_id, "pay")
    assert t["status"] == "FAILED" and t["error"]["code"] == "TOO_MANY_LEASE_LOSSES"
    assert t["attempt"] <= 1 + 5


def test_lease_loss_loop_on_reconcile_dispatch_escalates_to_a_human(env):
    """A reconcile dispatch that keeps losing its lease used to be re-enqueued forever.

    The effect state is UNKNOWN, so the task must not fail (that could hide an applied
    effect); after the lease-loss budget it is handed to a human instead.
    """
    _effect_capability(env, "test.effect.rloop", reconcile=True)
    env.coordinator("A")
    env.tick()
    nid, node = env.node()
    wf_id = submit(env, [{"id": "pay", "capability": "test.effect.rloop", "operation": "post", "input": {},
                          "max_attempts": 1}])
    env.tick()
    [item] = env.cp.claim(node, nid, 1)
    env.cp.effect_begin(node, nid, item)                 # effect may have been applied
    for _ in range(40):
        _expire_all(env)
        env.tick(2)
        if task(env, wf_id, "pay")["status"] == "NEEDS_RECONCILIATION":
            break
        env.cp.claim(node, nid, 1)
    t = task(env, wf_id, "pay")
    assert t["status"] == "NEEDS_RECONCILIATION"
    assert env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE kind='reconcile'") <= 1 + 5
    assert env.store.scalar("SELECT COUNT(*) FROM uao_dispatch WHERE kind='execute'") == 1   # never re-executed
    assert [a["kind"] for a in env.cp.list_approvals(env.admin)] == ["reconcile"]


# ------------------------------------------------------------------ tenant admission at submit (concurrency)
def _race_two_submits(env: Env, monkeypatch, quotas: dict, extra: dict | None = None,
                      *, lock_off: bool = False) -> tuple[int, list[str]]:
    """Two submits for one tenant in parallel; a barrier inside the submit transaction, after the
    tenant checks, proves both reached admission before either committed."""
    import threading

    from uao.distributed.control import ControlPlane

    env.cp.set_quotas(env.admin, "acme", quotas)
    barrier = threading.Barrier(2, timeout=3)
    original = ControlPlane._validate_steps

    def gated(self, *args, **kwargs):
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass        # the other submit is blocked on the tenant lock (expected once serialised)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ControlPlane, "_validate_steps", gated)
    if lock_off:
        monkeypatch.setattr(ControlPlane, "_lock_tenant_admission", lambda self, tx, tenant_id: None)
    outcomes: list[str] = []

    def run() -> None:
        try:
            submit(env, [_step()], **(extra or {}))
            outcomes.append("ok")
        except DistError as exc:
            outcomes.append(type(exc).__name__)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=20)
    active = env.store.scalar("SELECT COUNT(*) FROM uao_workflows WHERE tenant_id='acme'"
                              " AND status IN ('RUNNING','COMPENSATING')")
    return int(active), sorted(outcomes)


def test_max_active_workflows_is_atomic_across_concurrent_submits(env, monkeypatch):
    if env.store.dialect != "postgresql":
        pytest.skip("concurrent submit race needs PostgreSQL READ COMMITTED semantics")
    active, outcomes = _race_two_submits(env, monkeypatch, {"max_active_workflows": 1})
    assert outcomes == ["Overloaded", "ok"]
    assert active == 1


def test_max_active_workflows_race_harness_detects_unserialised_submits(env, monkeypatch):
    """Control: without the tenant admission lock the same harness admits both."""
    if env.store.dialect != "postgresql":
        pytest.skip("concurrent submit race needs PostgreSQL READ COMMITTED semantics")
    active, outcomes = _race_two_submits(env, monkeypatch, {"max_active_workflows": 1}, lock_off=True)
    assert outcomes == ["ok", "ok"]
    assert active == 2


def test_max_active_cost_is_atomic_across_concurrent_submits(env, monkeypatch):
    if env.store.dialect != "postgresql":
        pytest.skip("concurrent submit race needs PostgreSQL READ COMMITTED semantics")
    active, outcomes = _race_two_submits(env, monkeypatch, {"max_active_cost": 5}, {"budget": {"max_cost": 3}})
    assert outcomes == ["Overloaded", "ok"]
    assert active == 1


def test_no_submit_lock_without_tenant_admission_quota(env, monkeypatch):
    from uao.distributed.control import ControlPlane

    calls: list[str] = []
    original = ControlPlane._lock_tenant_admission
    monkeypatch.setattr(ControlPlane, "_lock_tenant_admission",
                        lambda self, tx, tenant_id: (calls.append(tenant_id), original(self, tx, tenant_id)))
    env.cp.set_quotas(env.admin, "acme", {"max_inflight_tasks": 3})
    submit(env, [_step()])
    assert calls == []
    env.cp.set_quotas(env.admin, "acme", {"max_active_workflows": 3})
    submit(env, [_step()])
    assert calls == ["acme"]
    env.cp.set_quotas(env.admin, "acme", {})


def test_tenant_active_cost_budget(env):
    """Tenant budget: the sum of budget.max_cost over active workflows stays within max_active_cost."""
    env.coordinator("A")
    nid, node = env.node()
    env.cp.set_quotas(env.admin, "acme", {"max_active_cost": 5})
    with pytest.raises(LimitExceeded):
        submit(env, [_step()])                                   # an active-cost budget needs a cap per workflow
    a = submit(env, [_step()], budget={"max_cost": 3})
    with pytest.raises(Overloaded) as exc:
        submit(env, [_step()], budget={"max_cost": 3})           # 3 + 3 > 5
    assert exc.value.detail["quota"] == "max_active_cost"
    b = submit(env, [_step()], budget={"max_cost": 2})           # 3 + 2 == 5 fits
    assert drive(env, nid, node, a)["status"] == "SUCCEEDED"     # finishing releases its committed cost
    c = submit(env, [_step()], budget={"max_cost": 3})
    for w in (b, c):
        assert drive(env, nid, node, w)["status"] == "SUCCEEDED"
    env.cp.set_quotas(env.admin, "acme", {})


def test_active_cost_inherits_the_per_workflow_cap(env):
    env.cp.set_quotas(env.admin, "acme", {"max_active_cost": 4, "max_cost_per_workflow": 2})
    submit(env, [_step()])
    submit(env, [_step()])
    with pytest.raises(Overloaded) as exc:
        submit(env, [_step()])
    assert exc.value.detail["quota"] == "max_active_cost"
    env.cp.set_quotas(env.admin, "acme", {})


def test_legacy_active_workflow_without_cap_counts_as_maximum(env):
    """Fail closed: an active workflow stored without a valid cap blocks new cost admissions."""
    legacy = submit(env, [_step()])
    env.store.execute("UPDATE uao_workflows SET budget_json='{}' WHERE workflow_id=?", (legacy,))
    env.cp.set_quotas(env.admin, "acme", {"max_active_cost": 1000})
    with pytest.raises(Overloaded) as exc:
        submit(env, [_step()], budget={"max_cost": 1})
    assert exc.value.detail["quota"] == "max_active_cost"
    env.cp.set_quotas(env.admin, "acme", {})


def test_sandbox_memory_cap_takes_the_smaller_of_manifest_and_declared_demand():
    from uao.connectors.process import sandbox_memory_mb

    assert sandbox_memory_mb({"memory_mb": 256}, None) == 256
    assert sandbox_memory_mb({}, {}) == 512
    assert sandbox_memory_mb({"memory_mb": 256}, {"memory_mb": 128}) == 128
    assert sandbox_memory_mb({"memory_mb": 256}, {"memory_mb": 4096}) == 256
    assert sandbox_memory_mb({"memory_mb": 256}, {"memory_mb": 8}) == 64
    for bad in (True, "128", -5, 0, float("nan")):
        assert sandbox_memory_mb({"memory_mb": 256}, {"memory_mb": bad}) == 256
    assert sandbox_memory_mb({"memory_mb": "x"}, None) == 512


def test_leased_dispatch_carries_its_resource_reservation(env):
    """The lease tells the worker what was reserved, so the sandbox can enforce it (UAO-P06-103)."""
    env.coordinator("A")
    nid, node = env.node(slots=4, resources={"cpu": 4, "memory_mb": 4096})
    with_demand = submit(env, [_step(resources={"cpu": 2, "memory_mb": 512})])
    without = submit(env, [_step()])
    env.tick(2)
    items = {i["workflow_id"]: i for i in env.cp.claim(node, nid, 4)}
    assert items[with_demand]["resources"] == {"cpu": 2, "memory_mb": 512}
    assert "resources" not in items[without]


def test_worker_passes_the_leased_reservation_to_the_connector():
    """Worker wiring for UAO-P06-103: InvocationContext.metadata['resources'] mirrors the lease."""
    from uao.distributed import worker as wmod
    from uao.distributed.builtin_manifests import effect_manifest

    seen: dict = {}

    class _Conn:
        def invoke(self, operation, payload, ctx):
            seen["resources"] = ctx.metadata.get("resources")
            raise RuntimeError("stop here")  # the report path is not under test

    w = object.__new__(wmod.Worker)
    w.node_id, w.fault, w.completed = "n1", None, 0
    w.connectors = type("R", (), {"create": staticmethod(lambda m: _Conn())})()
    w._report = lambda *a, **k: None
    w._should_stop = lambda lease: False
    manifest = effect_manifest("test.effect.wiring", "http://127.0.0.1:9")
    item = {"dispatch_id": "d1", "task_id": "t1", "workflow_id": "w1", "tenant_id": "acme", "idempotent": True,
            "kind": "execute", "idempotency_key": "k", "capability_id": "x", "operation": "transform",
            "manifest": manifest, "resources": {"cpu": 1, "memory_mb": 128}}
    w._execute(wmod.Lease(item=item, token="tok"))
    assert seen["resources"] == {"cpu": 1, "memory_mb": 128}
    seen.clear()
    w._execute(wmod.Lease(item={**item, "resources": None}, token="tok"))
    assert seen["resources"] == {}
