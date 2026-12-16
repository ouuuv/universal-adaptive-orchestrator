"""ABAC: site scope and data classification on every domain read/write, site-scoped approvals (ADR-0023).

SQLite and PostgreSQL (store_kind fixture).
"""

from __future__ import annotations

import pytest

from inproc import Env
from uao.distributed.builtin_manifests import ot_gateway_manifest
from uao.distributed.common import DistError, Forbidden, NotFound
from uao.domain.service import DomainAPI
from uao.security import abac


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    e.dom = DomainAPI(e.store)
    e.coordinator("A")
    yield e
    e.close()


def ent(env, etype, key, parent=None, actor=None, **attrs):
    return env.dom.upsert(actor or env.admin, {"tenant_id": "acme", "type": etype, "key": key, "name": key,
                                               "parent": parent, "attrs": attrs})


def principal(env, roles, **attrs):
    res = env.cp.create_principal(env.admin, tenant_id="acme", name="p", roles=roles, attrs=attrs)
    return env.cp.authenticate(res["token"])


def two_sites(env):
    ent(env, "Org", "acme-co")
    s1 = ent(env, "Site", "plant1", "Org:acme-co")["entity_id"]
    s2 = ent(env, "Site", "plant2", "Org:acme-co")["entity_id"]
    ent(env, "Line", "L1", "Site:plant1")
    ent(env, "Line", "L2", "Site:plant2")
    ent(env, "Machine", "M1", "Line:L1")
    ent(env, "Machine", "M2", "Line:L2")
    env.dom.link(env.admin, {"tenant_id": "acme", "type": "depends_on", "src": "Line:L1", "dst": "Line:L2"})
    return s1, s2


def test_policy_function_is_deterministic():
    class P:
        is_admin = False

        def __init__(self, attrs):
            self.attrs = attrs

    assert abac.explain(P({}), site_id=None, classification=None).allow
    assert abac.explain(P({"sites": ["s1"]}), site_id="s2", classification="public").reason == "site_not_authorised"
    assert abac.explain(P({"sites": ["s1"]}), site_id=None, classification="public").reason == "site_not_authorised"
    assert abac.explain(P({"sites": ["*"]}), site_id="s2", classification="internal").allow
    assert abac.explain(P({}), site_id=None, classification="confidential").reason == "clearance_insufficient"
    assert abac.explain(P({"clearance": "restricted"}), site_id=None, classification="restricted").allow
    assert abac.classification_of({"classification": "bogus"}) == "restricted"   # unknown = most sensitive


def test_site_scope_applies_to_every_read_path(env):
    s1, s2 = two_sites(env)
    env.dom.record_fact(env.admin, {"tenant_id": "acme", "subject": "Machine:M2", "predicate": "temp", "value": 70,
                             "provenance": {"source": "sensor"}})
    op1 = principal(env, ["operator"], sites=[s1])
    # entity, history, facts, impact of a foreign-site object: not found (no existence oracle)
    for call in (lambda: env.dom.get(op1, "Machine:M2"), lambda: env.dom.history(op1, "Machine:M2"),
                 lambda: env.dom.facts(op1, "Machine:M2"), lambda: env.dom.impact(op1, "Line:L2")):
        with pytest.raises(NotFound):
            call()
    # own site is readable; neighbours from the other site are filtered
    res = env.dom.get(op1, "Line:L1")
    assert res["entity"]["site_id"] == s1
    assert res["outgoing"] == []                       # depends_on -> Line:L2 (plant2) hidden
    assert {c["key"] for c in res["children"]} == {"M1"}
    assert {e["key"] for e in env.dom.list(op1, etype="Machine")} == {"M1"}
    # impact discloses how many impacted objects were hidden
    imp = env.dom.impact(env.admin, "Line:L2", tenant_id="acme")
    assert any(i["ref"] == "Line:L1" for i in imp["impacted"])
    # linking to an invisible entity is refused as not found
    with pytest.raises(NotFound):
        env.dom.link(op1, {"type": "depends_on", "src": "Line:L1", "dst": "Machine:M2"})
    with pytest.raises(Forbidden):
        env.dom.export(op1)


def test_classification_vs_clearance(env):
    s1, _ = two_sites(env)
    ent(env, "Policy", "safety-case", "Site:plant1", classification="restricted")
    ent(env, "Policy", "handbook", "Site:plant1", classification="public")
    internal = principal(env, ["operator"])
    confidential = principal(env, ["operator"], clearance="confidential")
    restricted = principal(env, ["operator", "auditor"], clearance="restricted")

    with pytest.raises(NotFound):
        env.dom.get(internal, "Policy:safety-case")
    assert env.dom.get(restricted, "Policy:safety-case")["entity"]["key"] == "safety-case"
    assert {e["key"] for e in env.dom.list(internal, etype="Policy")} == {"handbook"}
    imp = env.dom.impact(internal, "Site:plant1")
    assert imp["hidden_by_policy"] >= 1
    # writing data above one's clearance is forbidden; so is changing a restricted object
    with pytest.raises(Forbidden):
        ent(env, "Policy", "secret2", "Site:plant1", actor=confidential, classification="restricted")
    with pytest.raises(Forbidden):
        env.dom.transition(confidential, "Policy:safety-case", "ACTIVE", tenant_id="acme")
    ent(env, "Policy", "conf1", "Site:plant1", actor=confidential, classification="confidential")
    with pytest.raises(DistError):
        ent(env, "Policy", "bad", "Site:plant1", classification="top-secret")
    # export needs clearance for the most sensitive object in the tenant
    with pytest.raises(Forbidden):
        env.dom.export(principal(env, ["auditor"], clearance="confidential"))
    assert env.dom.export(restricted)["entities"]


def test_principal_attributes_are_validated(env):
    with pytest.raises(DistError):
        principal(env, ["operator"], clearance="ultra")
    with pytest.raises(DistError):
        principal(env, ["operator"], sites="plant1")


def _ot_capability(env):
    env.cp.register_capability(env.admin, ot_gateway_manifest("acme.ot.plant1", "http://127.0.0.1:9", site="plant1"),
                               tenant_id="*")
    for target in ("quarantined", "inspected", "tested", "approved", "active"):
        env.cp.transition_capability(env.admin, "acme.ot.plant1", target)


SETPOINT = [{"id": "sp", "capability": "acme.ot.plant1", "operation": "write_setpoint",
             "input": {"tag": "line1.oven.setpoint", "value": 180}}]


def test_ot_steps_are_routed_to_the_gateway_site_and_approvals_are_site_scoped(env):
    s1, s2 = two_sites(env)
    _ot_capability(env)
    with pytest.raises(DistError):                    # a plant1 gateway cannot be pinned to another site
        env.cp.submit_workflow(env.admin, {"goal": "g", "tenant_id": "acme",
                                           "steps": [{**SETPOINT[0], "requirements": {"site": "plant2"}}]})
    submitter = principal(env, ["submitter"])
    wf = env.cp.submit_workflow(submitter, {"goal": "set oven", "tenant_id": "acme", "steps": SETPOINT})
    task = env.store.query_one("SELECT requirements_json FROM uao_tasks WHERE workflow_id=?", (wf["workflow_id"],))
    assert '"site": "plant1"' in task["requirements_json"].replace('":"', '": "')
    env.tick(3)
    appr = env.store.query_one("SELECT approval_id, scope_hash, context_json FROM uao_approvals WHERE workflow_id=?",
                               (wf["workflow_id"],))
    assert appr is not None and "plant1" in appr["context_json"]

    other_site_owner = principal(env, ["site_owner"], sites=[s2])
    owner = principal(env, ["site_owner"], sites=[s1])
    safety = principal(env, ["safety_officer"], sites=[s1])
    # Still denied; since ADR-0026 the answer is NotFound (the approval belongs to a workflow the
    # approver cannot see -- same answer as a missing id, no existence oracle).
    with pytest.raises(NotFound):
        env.cp.decide_approval(other_site_owner, appr["approval_id"], "approve", scope=appr["scope_hash"])
    assert env.cp.decide_approval(owner, appr["approval_id"], "approve", scope=appr["scope_hash"])["status"] == "PENDING"
    assert env.cp.decide_approval(safety, appr["approval_id"], "approve",
                                  scope=appr["scope_hash"])["status"] == "APPROVED"


# ------------------------------------------------------------------ workflow / task / approval site scope (ADR-0025)
def _wf(env, actor, site, step_id="s"):
    return env.cp.submit_workflow(actor, {"goal": f"g-{site}", "tenant_id": "acme",
                                          "steps": [{"id": step_id, "capability": "uao.builtin.text-normalizer", "operation": "normalize",
                                                     "input": {"text": "x"}, "requirements": {"site": site}}]})


def test_workflow_reads_and_listings_are_site_scoped(env):
    s1, s2 = two_sites(env)
    submitter = principal(env, ["submitter"])
    wf1 = _wf(env, submitter, "plant1")["workflow_id"]
    wf2 = _wf(env, submitter, "plant2")["workflow_id"]
    wf_any = _wf(env, submitter, "*")["workflow_id"]
    op1 = principal(env, ["operator"], sites=[s1])
    by_label = principal(env, ["operator"], sites=["plant2"])       # a routing label is accepted as well
    unrestricted = principal(env, ["operator"])

    assert {w["workflow_id"] for w in env.cp.list_workflows(op1)} == {wf1}
    assert {w["workflow_id"] for w in env.cp.list_workflows(by_label)} == {wf2}
    assert {w["workflow_id"] for w in env.cp.list_workflows(unrestricted)} >= {wf1, wf2, wf_any}
    assert {w["workflow_id"] for w in env.cp.list_workflows(env.admin)} >= {wf1, wf2, wf_any}

    assert env.cp.get_workflow(op1, wf1)["tasks"][0]["step_id"] == "s"
    assert env.cp.events(op1, wf1)
    assert env.cp.trace(op1, wf1)["trace_id"]
    for hidden in (wf2, wf_any):                                # other site, and site-less (tenant-wide)
        for read in (env.cp.get_workflow, env.cp.events, env.cp.trace):
            with pytest.raises(NotFound):                       # same answer as a missing id: no existence oracle
                read(op1, hidden)
        with pytest.raises(NotFound):
            env.cp.command(op1, hidden, "pause")
    assert env.cp.command(op1, wf1, "pause")["accepted"]


def test_site_restricted_principals_submit_only_to_their_sites(env):
    s1, _ = two_sites(env)
    sub1 = principal(env, ["submitter"], sites=[s1])
    ok = _wf(env, sub1, "plant1")["workflow_id"]
    assert [w["workflow_id"] for w in env.cp.list_workflows(sub1)] == [ok]
    for site in ("plant2", "*"):
        with pytest.raises(Forbidden) as exc:
            _wf(env, sub1, site)
        assert exc.value.detail == {"sites": [site]}
    assert env.store.scalar("SELECT COUNT(*) FROM uao_workflows") == 1     # nothing was written


def test_workflow_site_scope_is_recorded_from_resolved_routing(env):
    s1, _ = two_sites(env)
    _ot_capability(env)
    submitter = principal(env, ["submitter"])
    wf = env.cp.submit_workflow(submitter, {"goal": "set oven", "tenant_id": "acme", "steps": SETPOINT})
    rows = env.store.query("SELECT site FROM uao_workflow_sites WHERE workflow_id=?", (wf["workflow_id"],))
    assert [r["site"] for r in rows] == ["plant1"]                # gateway tag, not the "*" default
    human = env.cp.submit_workflow(submitter, {"goal": "repair", "tenant_id": "acme", "steps": [
        {"id": "h", "kind": "human", "title": "Repair", "assignee": {"role": "maint-tech", "site": "plant1"}}]})
    rows = env.store.query("SELECT site FROM uao_workflow_sites WHERE workflow_id=?", (human["workflow_id"],))
    assert [r["site"] for r in rows] == ["plant1"]                # human step: the assignee's site
    op1 = principal(env, ["operator"], sites=[s1])
    assert {w["workflow_id"] for w in env.cp.list_workflows(op1)} == {wf["workflow_id"], human["workflow_id"]}


def test_legacy_workflows_without_site_scope_fail_closed(env):
    s1, _ = two_sites(env)
    wf = _wf(env, principal(env, ["submitter"]), "plant1")["workflow_id"]
    env.store.execute("DELETE FROM uao_workflow_sites WHERE workflow_id=?", (wf,))   # as before migration 3
    op1 = principal(env, ["operator"], sites=[s1])
    assert env.cp.list_workflows(op1) == []
    with pytest.raises(NotFound):
        env.cp.get_workflow(op1, wf)
    assert env.cp.get_workflow(principal(env, ["operator"]), wf)["workflow_id"] == wf


def test_approval_listing_is_site_scoped(env):
    s1, s2 = two_sites(env)
    _ot_capability(env)
    wf = env.cp.submit_workflow(principal(env, ["submitter"]),
                                {"goal": "set oven", "tenant_id": "acme", "steps": SETPOINT})
    env.tick(3)
    owner1 = principal(env, ["site_owner"], sites=[s1])
    owner2 = principal(env, ["site_owner"], sites=[s2])
    assert [a["workflow_id"] for a in env.cp.list_approvals(owner1)] == [wf["workflow_id"]]
    assert env.cp.list_approvals(owner2) == []
    assert [a["workflow_id"] for a in env.cp.list_approvals(env.admin)] == [wf["workflow_id"]]


def test_audit_listing_is_site_scoped_for_restricted_auditors(env):
    s1, _ = two_sites(env)
    submitter = principal(env, ["submitter"])
    wf1 = _wf(env, submitter, "plant1")["workflow_id"]
    wf2 = _wf(env, submitter, "plant2")["workflow_id"]
    rows = env.store.query("SELECT * FROM uao_audit_chain ORDER BY seq")
    assert {r["resource_type"] for r in rows} > {"workflow"}            # principal/entity rows exist too
    auditor1 = principal(env, ["auditor"], sites=[s1])
    seen = env.cp.visible_audit_rows(auditor1, rows)
    assert seen and {(r["resource_type"], r["resource_id"]) for r in seen} == {("workflow", wf1)}
    assert len(env.cp.visible_audit_rows(principal(env, ["auditor"]), rows)) == len(rows)
    assert wf2 not in {r["resource_id"] for r in seen}


def test_tenant_usage_aggregates_are_site_scoped(env):
    """UAO-P08-004 / UAO-P09-101: a site-restricted principal must not learn counts or costs of other sites
    (or of site-less / legacy workflows) through the tenant usage aggregate. Unrestricted readers keep the
    tenant-wide view."""
    s1, _ = two_sites(env)
    submitter = principal(env, ["submitter"])
    wf1 = _wf(env, submitter, "plant1")["workflow_id"]
    wf2 = _wf(env, submitter, "plant2")["workflow_id"]
    wf_any = _wf(env, submitter, "*")["workflow_id"]
    legacy = _wf(env, submitter, "plant1")["workflow_id"]
    env.store.execute("DELETE FROM uao_workflow_sites WHERE workflow_id=?", (legacy,))   # pre-migration row
    for wf, cost in ((wf1, 1.0), (wf2, 20.0), (wf_any, 300.0), (legacy, 4000.0)):
        env.store.execute("UPDATE uao_workflows SET usage_json=? WHERE workflow_id=?", (f'{{"cost": {cost}}}', wf))

    op1 = principal(env, ["operator"], sites=[s1])
    scoped = env.cp.tenant_usage(op1, "acme")
    assert sum(scoped["workflows"]["by_status"].values()) == 1
    assert scoped["cost"]["consumed_total"] == 1.0
    assert scoped["scope"] == {"site_restricted": True}

    no_sites = principal(env, ["operator"], sites=[])                  # restricted to nothing: sees nothing
    empty = env.cp.tenant_usage(no_sites, "acme")
    assert empty["workflows"]["by_status"] == {} and empty["cost"]["consumed_total"] == 0.0

    for reader in (principal(env, ["operator"]), env.admin):          # unrestricted view is unchanged
        full = env.cp.tenant_usage(reader, "acme")
        assert sum(full["workflows"]["by_status"].values()) == 4
        assert full["cost"]["consumed_total"] == 4321.0
        assert full["scope"] == {"site_restricted": False}
