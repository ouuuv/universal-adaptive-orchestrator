"""Site scope is enforced consistently on every workflow-derived and site-bound object (ADR-0026).

Covers the gaps closed after ADR-0025: approval decisions without a context site, human tasks (list/get/act),
dead letters, nodes (list/history/admin); plus mixed tagged/untagged workflows, references to objects of
another site (same answer as a missing id) and the migration-3 rollback / roll-forward path.
SQLite and PostgreSQL (store_url fixture).
"""

from __future__ import annotations

import time

import pytest

from inproc import Env
from uao.distributed.common import NotFound
from uao.domain.humantasks import HumanTaskAPI
from uao.domain.service import DomainAPI
from uao.store import dumps
from uao.store.migrations import migrate, rollback, schema_version


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    e.dom = DomainAPI(e.store)
    e.hts = HumanTaskAPI(e.store)
    e.coordinator("A")
    yield e
    e.close()


def principal(env, roles, **attrs):
    res = env.cp.create_principal(env.admin, tenant_id="acme", name="p", roles=roles, attrs=attrs or None)
    return env.cp.authenticate(res["token"])


def step(sid, site, **extra):
    return {"id": sid, "capability": "uao.builtin.text-normalizer", "operation": "normalize",
            "input": {"text": "x"}, "requirements": {"site": site}, **extra}


def submit(env, actor, *steps):
    return env.cp.submit_workflow(actor, {"goal": "g", "tenant_id": "acme", "steps": list(steps)})["workflow_id"]


def test_mixed_tagged_and_untagged_workflows(env):
    sub = principal(env, ["submitter"])
    only1 = submit(env, sub, step("a", "plant1"))
    mixed_any = submit(env, sub, step("a", "plant1"), step("b", "*"))       # tagged + site-less step
    mixed_two = submit(env, sub, step("a", "plant1"), step("b", "plant2"))   # spans two sites
    op1 = principal(env, ["operator"], sites=["plant1"])
    op12 = principal(env, ["operator"], sites=["plant1", "plant2"])
    assert {w["workflow_id"] for w in env.cp.list_workflows(op1)} == {only1}
    assert {w["workflow_id"] for w in env.cp.list_workflows(op12)} == {only1, mixed_two}
    for hidden in (mixed_any, mixed_two):
        with pytest.raises(NotFound):
            env.cp.get_workflow(op1, hidden)
    with pytest.raises(NotFound):                                          # "*" is never a site label
        env.cp.get_workflow(op12, mixed_any)
    assert env.cp.get_workflow(op12, mixed_two)["workflow_id"] == mixed_two
    assert env.cp.get_workflow(principal(env, ["operator"]), mixed_any)["workflow_id"] == mixed_any


def test_approval_without_context_site_is_scoped_by_its_workflow(env):
    sub = principal(env, ["submitter"])
    wf2 = submit(env, sub, step("a", "plant2", requires_approval=True))
    deadline = time.time() + 10
    while time.time() < deadline and not env.cp.list_approvals(env.admin):
        env.tick()
    [apr] = env.cp.list_approvals(env.admin)
    assert apr["workflow_id"] == wf2
    ap1 = principal(env, ["approver"], sites=["plant1"])
    ap2 = principal(env, ["approver"], sites=["plant2"])
    assert env.cp.list_approvals(ap1) == []
    # Regression: before ADR-0026 a plant1-only approver could decide this approval (no context site).
    with pytest.raises(NotFound):
        env.cp.decide_approval(ap1, apr["approval_id"], "approve", scope=apr["scope_hash"])
    with pytest.raises(NotFound):                                          # same answer as a missing id
        env.cp.decide_approval(ap1, "apr_does_not_exist", "approve", scope=apr["scope_hash"])
    assert env.cp.decide_approval(ap2, apr["approval_id"], "approve", scope=apr["scope_hash"])["status"] == "APPROVED"


def _htask(env, wf_id, htask_id):
    t = time.time()
    env.store.execute(
        "INSERT INTO uao_human_tasks(htask_id, tenant_id, workflow_id, task_id, partition_id, title, spec_json, state,"
        " requested_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (htask_id, "acme", wf_id, "task_" + htask_id, 0, "t", dumps({}), "OFFERED", "test", t, t))


def test_human_tasks_are_scoped_by_their_workflow(env):
    sub = principal(env, ["submitter"])
    wf1, wf2 = submit(env, sub, step("a", "plant1")), submit(env, sub, step("a", "plant2"))
    wf_any = submit(env, sub, step("a", "*"))
    _htask(env, wf1, "ht1")
    _htask(env, wf2, "ht2")
    _htask(env, wf_any, "htx")
    _htask(env, "wf_legacy_without_site_rows", "htl")
    op1 = principal(env, ["operator"], sites=["plant1"])
    none = principal(env, ["operator"], sites=[])
    assert [h["htask_id"] for h in env.hts.list(op1)] == ["ht1"]
    assert [h["htask_id"] for h in env.hts.list(op1, workflow_id=wf2)] == []
    assert env.hts.list(none) == []
    assert env.hts.get(op1, "ht1")["htask_id"] == "ht1"
    for hidden in ("ht2", "htx", "htl", "ht_missing"):
        with pytest.raises(NotFound):
            env.hts.get(op1, hidden)
        with pytest.raises(NotFound):                                      # act paths load through the same check
            env.hts.accept(op1, hidden)
    assert {h["htask_id"] for h in env.hts.list(env.admin)} == {"ht1", "ht2", "htx", "htl"}
    assert {h["htask_id"] for h in env.hts.list(principal(env, ["operator"]))} == {"ht1", "ht2", "htx", "htl"}


def test_dead_letters_are_scoped_by_their_workflow(env):
    sub = principal(env, ["submitter"])
    wf1, wf2 = submit(env, sub, step("a", "plant1")), submit(env, sub, step("a", "plant2"))
    for i, wf in enumerate((wf1, wf2, None)):
        payload = {"tenant_id": "acme", **({"workflow_id": wf} if wf else {})}
        env.store.execute("INSERT INTO uao_dead_letters(message_id, source, topic, payload_json, error, attempts,"
                          " created_at) VALUES (?,?,?,?,?,?,?)", (f"m{i}", "outbox", "t", dumps(payload), "e", 1, 0.0))
    op1 = principal(env, ["operator"], sites=["plant1"])
    assert [d["message_id"] for d in env.cp.dead_letters(op1)] == ["m0"]
    assert {d["message_id"] for d in env.cp.dead_letters(principal(env, ["operator"]))} == {"m0", "m1", "m2"}


def test_nodes_are_scoped_by_their_site(env):
    n1, _ = env.node(site="plant1", tenant="acme")
    n2, _ = env.node(site="plant2", tenant="acme")
    nx, _ = env.node(site="*", tenant="acme")
    op1 = principal(env, ["operator"], sites=["plant1"])
    assert [n["node_id"] for n in env.cp.list_nodes(op1)] == [n1]
    assert env.cp.node_history(op1, n1) is not None
    for hidden in (n2, nx, "node_missing"):
        with pytest.raises(NotFound):
            env.cp.node_history(op1, hidden)
        with pytest.raises(NotFound):
            env.cp.node_admin(op1, hidden, "drain")
    assert env.cp.node_admin(op1, n1, "drain")
    assert {n["node_id"] for n in env.cp.list_nodes(principal(env, ["operator"]))} >= {n1, n2, nx}


def test_site_scope_survives_migration_rollback_and_roll_forward(env):
    sub = principal(env, ["submitter"])
    wf1, wf2 = submit(env, sub, step("a", "plant1")), submit(env, sub, step("a", "plant2"))
    op1 = principal(env, ["operator"], sites=["plant1"])
    rollback(env.store, 3)
    assert schema_version(env.store) == 2
    # Rolled back: restricted principals fail closed (an error, never unfiltered data) ...
    for read in (lambda: env.cp.list_workflows(op1), lambda: env.cp.get_workflow(op1, wf1),
                 lambda: env.cp.get_workflow(op1, wf2)):
        with pytest.raises(Exception):
            read()
    # ... unrestricted principals are unaffected.
    assert env.cp.get_workflow(env.admin, wf2)["workflow_id"] == wf2
    assert migrate(env.store) == [3]
    # Rolled forward: the retired table is renamed back, site rows are intact, scope is unchanged.
    assert {w["workflow_id"] for w in env.cp.list_workflows(op1)} == {wf1}
    with pytest.raises(NotFound):
        env.cp.get_workflow(op1, wf2)


def test_http_routes_apply_the_same_scope(store_url, tmp_path):
    from fastapi.testclient import TestClient

    from uao.distributed.server import Replica, create_app

    token_file = tmp_path / "admin.tok"
    replica = Replica(store_url, run_coordinator=False, replica_id="http-scope", bootstrap_token_file=str(token_file))
    with TestClient(create_app(replica)) as client:
        admin = {"Authorization": "Bearer " + token_file.read_text().strip()}
        assert client.post("/v1/admin/tenants", json={"tenant_id": "acme", "name": "Acme"}, headers=admin).status_code == 200

        def who(roles, **attrs):
            r = client.post("/v1/admin/principals", headers=admin,
                            json={"tenant_id": "acme", "name": "p", "roles": roles, "attrs": attrs or None})
            assert r.status_code == 200, r.text
            return {"Authorization": "Bearer " + r.json()["token"]}

        sub = who(["submitter"])
        wf = {}
        for site in ("plant1", "plant2"):
            r = client.post("/v1/workflows", headers=sub, json={"goal": "g", "tenant_id": "acme", "steps": [step("a", site)]})
            assert r.status_code == 200, r.text
            wf[site] = r.json()["workflow_id"]
        nodes = {}
        for site in ("plant1", "plant2"):
            enr = client.post("/v1/admin/enrollment-tokens", headers=admin,
                              json={"pool": "default", "site": site, "tenant_id": "acme"}).json()
            r = client.post("/v1/nodes/register", json={"enrollment_token": enr["enrollment_token"], "info": {"name": site}})
            assert r.status_code == 200, r.text
            nodes[site] = r.json()["node_id"]
        store = replica.store
        for i, site in enumerate(("plant1", "plant2")):
            _htask(type("E", (), {"store": store}), wf[site], f"ht_{site}")
            store.execute("INSERT INTO uao_dead_letters(message_id, source, topic, payload_json, error, attempts,"
                          " created_at) VALUES (?,?,?,?,?,?,?)",
                          (f"m_{site}", "outbox", "t", dumps({"tenant_id": "acme", "workflow_id": wf[site]}), "e", 1, 0.0))

        op1 = who(["operator"], sites=["plant1"])
        assert [n["node_id"] for n in client.get("/v1/nodes", headers=op1).json()] == [nodes["plant1"]]
        assert client.get(f"/v1/nodes/{nodes['plant2']}/history", headers=op1).status_code == 404
        assert client.post(f"/v1/nodes/{nodes['plant2']}/drain", headers=op1, json={}).status_code == 404
        assert [d["message_id"] for d in client.get("/v1/dlq", headers=op1).json()] == ["m_plant1"]
        assert [h["htask_id"] for h in client.get("/v1/human-tasks", headers=op1).json()] == ["ht_plant1"]
        assert client.get("/v1/human-tasks/ht_plant2", headers=op1).status_code == 404
        assert client.post("/v1/human-tasks/ht_plant2/accept", headers=op1, json={}).status_code == 404
        assert len(client.get("/v1/nodes", headers=admin).json()) >= 2
        assert {h["htask_id"] for h in client.get("/v1/human-tasks", headers=admin).json()} == {"ht_plant1", "ht_plant2"}
