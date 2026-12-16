"""UAO-P08-101: negative privilege-escalation tests for principal administration and node identity.

Reproduced before the fix (TEST_EVIDENCE/p08-101):
1. An admin of tenant `beta` created a principal with `kind="node"` and `attrs.node_id` set to a node
   enrolled for tenant `acme`.
2. With that token they claimed one of `acme`'s tasks, input included.
3. They then reported a forged result, and the coordinator applied it to `acme`'s workflow.
"""
from __future__ import annotations

import pytest

from inproc import Env
from test_core_inproc import TWO_STEPS, submit
from uao.distributed.common import DistError, Forbidden, NotFound
from uao.store import Tx


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    e.coordinator("A")
    e.cp.create_tenant(e.admin, "beta", "Beta")
    yield e
    e.close()


@pytest.mark.parametrize("kind", ["node", "Node", "admin", "", "system"])
def test_admins_cannot_mint_node_or_unknown_principal_kinds(env, kind):
    beta_admin = env.user("beta", ["admin"])
    for actor, tenant in ((beta_admin, "beta"), (env.admin, "acme")):     # tenant admin and platform admin
        with pytest.raises(DistError):
            env.cp.create_principal(actor, tenant_id=tenant, name="x", roles=["viewer"], kind=kind)


@pytest.mark.parametrize("attrs", [{"node_id": "node_x"}, {"cert_sha256": "sha256:" + "a" * 64}])
def test_platform_owned_attributes_cannot_be_set_by_admins(env, attrs):
    with pytest.raises(DistError):
        env.cp.create_principal(env.admin, tenant_id="acme", name="x", roles=["viewer"], attrs=attrs)


def test_service_and_user_principals_are_still_creatable(env):
    for kind in ("user", "service"):
        res = env.cp.create_principal(env.admin, tenant_id="acme", name="x", roles=["viewer"], kind=kind)
        assert env.cp.authenticate(res["token"]).kind == kind


def _legacy_forged_node_principal(env, tenant: str, node_id: str) -> object:
    """A node-kind principal as it could be created before the fix, written straight into the store."""
    def _tx(tx: Tx):
        return env.cp._insert_principal(tx, tenant_id=tenant, kind="node", name="forged", roles=["viewer"],
                                        attrs={"node_id": node_id})

    _, token = env.store.run_tx(_tx)
    return env.cp.authenticate(token)


@pytest.mark.parametrize("forger_tenant", ["beta", "acme"])
def test_a_pre_existing_forged_node_principal_cannot_act_as_the_node(env, forger_tenant):
    node_id, node = env.node(tenant="acme")
    wf = submit(env, TWO_STEPS)
    env.tick(2)
    forged = _legacy_forged_node_principal(env, forger_tenant, node_id)
    for call in (lambda: env.cp.claim(forged, node_id, 4),
                 lambda: env.cp.heartbeat(forged, node_id, []),
                 lambda: env.cp.register_node(enrollment_token=None, credential=forged, info={"name": "x"})):
        with pytest.raises((Forbidden, NotFound)):
            call()
    # the genuine node still works and its task is untouched by the forger
    items = env.cp.claim(node, node_id, 4)
    assert items and all(i["workflow_id"] == wf for i in items)
    with pytest.raises(Forbidden):
        env.cp.report(forged, node_id, {"dispatch_id": items[0]["dispatch_id"],
                                        "lease_token": items[0]["lease_token"], "kind": "result",
                                        "payload": {"output": {"text": "FORGED"}}})


def test_a_node_credential_cannot_act_for_another_node(env):
    a_id, a = env.node(tenant="acme")
    b_id, _ = env.node(tenant="acme")
    with pytest.raises(Forbidden):
        env.cp.claim(a, b_id, 1)
    with pytest.raises(Forbidden):
        env.cp.heartbeat(a, b_id, [])


def test_node_credentials_have_no_user_powers(env):
    _, node = env.node(tenant="acme")
    with pytest.raises(Forbidden):
        env.cp.submit_workflow(node, {"goal": "g", "tenant_id": "acme", "steps": TWO_STEPS})
    with pytest.raises(Forbidden):
        env.cp.create_principal(node, tenant_id="acme", name="x", roles=["viewer"])
    with pytest.raises(Forbidden):
        env.cp.set_quotas(node, "acme", {"max_active_workflows": 1})
    assert env.cp.list_workflows(node) == []
