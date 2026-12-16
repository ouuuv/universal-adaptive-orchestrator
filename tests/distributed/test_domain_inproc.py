"""Phase 2: enterprise/factory domain model, knowledge provenance and human work items.

Runs on SQLite and PostgreSQL (store_kind fixture). Drives the ControlPlane, the domain API and the
coordinators in-process so escalation timing and concurrent accepts can be forced deterministically.
"""

from __future__ import annotations

import threading
import time

import pytest

from inproc import Env
from uao.distributed.audit import verify_chain
from uao.distributed.common import Conflict, DistError, Forbidden, NotFound
from uao.domain.humantasks import HumanTaskAPI
from uao.domain.model import CATEGORIES, ENTITY_TYPES
from uao.domain.service import DomainAPI

MANDATED = ["Org", "BusinessUnit", "Site", "Department", "Team", "Role", "Person", "Process", "Policy", "KPI", "SLA",
            "Schedule", "Shift", "WorkOrder", "Approval", "Asset", "Machine", "Line", "Cell", "WorkCenter", "Inventory",
            "Material", "Supplier", "Workflow", "Task", "Dependency", "Resource", "Constraint", "Budget", "Risk",
            "Event", "Alarm", "Incident", "MaintenanceRequest", "QualityCase", "Delivery"]


@pytest.fixture
def env(store_url):
    e = Env(store_url)
    e.dom = DomainAPI(e.store)
    e.hts = HumanTaskAPI(e.store)
    e.coordinator("A")
    yield e
    e.close()


def ent(env, etype, key, parent=None, **attrs):
    return env.dom.upsert(env.admin, {"tenant_id": "acme", "type": etype, "key": key, "name": key, "parent": parent,
                                      "attrs": attrs})


def rel(env, rtype, src, dst):
    return env.dom.link(env.admin, {"tenant_id": "acme", "type": rtype, "src": src, "dst": dst})


def hhmm(t: float) -> str:
    g = time.gmtime(t)
    return f"{g.tm_hour:02d}:{g.tm_min:02d}"


def person(env, key, *, team=None, roles=(), shift=None, manager=None, parent=None):
    principal = env.cp.create_principal(env.admin, tenant_id="acme", name=key, roles=["worker"])
    env.dom.upsert(env.admin, {"tenant_id": "acme", "type": "Person", "key": key, "name": key,
                               "parent": parent or (f"Team:{team}" if team else None),
                               "principal_id": principal["principal_id"]})
    for r in roles:
        rel(env, "holds_role", f"Person:{key}", f"Role:{r}")
    if shift:
        rel(env, "works_shift", f"Person:{key}", f"Shift:{shift}")
    if manager:
        rel(env, "reports_to", f"Person:{key}", f"Person:{manager}")
    return env.cp.authenticate(principal["token"])


def plant(env):
    """Org -> Site -> Line -> Machine plus a maintenance team with on/off shifts."""
    t = time.time()
    ent(env, "Org", "acme-co")
    ent(env, "Site", "plant1", "Org:acme-co", kind="plant")
    ent(env, "Department", "maintenance", "Site:plant1")
    ent(env, "Team", "maint-a", "Department:maintenance")
    ent(env, "Role", "maint-tech", "Org:acme-co")
    ent(env, "Role", "maint-supervisor", "Org:acme-co")
    ent(env, "Shift", "now", "Site:plant1", start=hhmm(t - 7200), end=hhmm(t + 7200))
    ent(env, "Shift", "later", "Site:plant1", start=hhmm(t + 3 * 3600), end=hhmm(t + 5 * 3600))
    ent(env, "Line", "L1", "Site:plant1")
    ent(env, "Machine", "L1-M1", "Line:L1", criticality="high")
    people = {
        "sup": person(env, "sup", team="maint-a", roles=["maint-supervisor"], shift="now"),
        "tech1": person(env, "tech1", team="maint-a", roles=["maint-tech"], shift="now", manager="sup"),
        "tech2": person(env, "tech2", team="maint-a", roles=["maint-tech"], shift="later", manager="sup"),
    }
    return people


def submit(env, steps, actor=None):
    return env.cp.submit_workflow(actor or env.admin, {"goal": "domain test", "tenant_id": "acme",
                                                      "steps": steps})["workflow_id"]


def task_of(env, wf_id, step):
    return next(t for t in env.cp.get_workflow(env.admin, wf_id)["tasks"] if t["step_id"] == step)


def htask(env, wf_id):
    rows = env.hts.list(env.admin, workflow_id=wf_id)
    assert len(rows) == 1
    return rows[0]


def until(env, cond, rounds=200):
    for _ in range(rounds):
        env.tick()
        value = cond()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("condition not reached")


# ---------------------------------------------------------------------------- entity model
def test_model_covers_every_mandated_entity_type():
    assert sorted(MANDATED) == sorted(ENTITY_TYPES)
    assert sum(len(v) for v in CATEGORIES.values()) == len(MANDATED)


def test_entity_validation_versioning_state_machines_and_archive(env):
    ent(env, "Org", "acme-co")
    ent(env, "Site", "plant1", "Org:acme-co", kind="plant")
    ent(env, "Line", "L1", "Site:plant1")
    with pytest.raises(DistError) as exc:
        ent(env, "Machine", "orphan")  # Machine needs a Line/Cell/WorkCenter parent
    assert "requires a parent" in str(exc.value.detail)
    with pytest.raises(DistError):
        ent(env, "Machine", "bad", "Line:L1", criticality="extreme")
    with pytest.raises(DistError):
        ent(env, "Machine", "bad", "Site:plant1")  # wrong parent type
    with pytest.raises(DistError):
        ent(env, "Spaceship", "x")
    m = ent(env, "Machine", "L1-M1", "Line:L1", criticality="high")
    assert m["site_id"] == env.dom.get(env.admin, "Site:plant1", tenant_id="acme")["entity"]["entity_id"]
    assert m["attrs"]["state"] == "RUNNING" and m["version"] == 1
    m2 = env.dom.upsert(env.admin, {"tenant_id": "acme", "type": "Machine", "key": "L1-M1", "attrs": {"vendor": "X"},
                                    "if_version": 1})
    assert m2["version"] == 2 and m2["attrs"]["criticality"] == "high"  # merge semantics
    with pytest.raises(Conflict):
        env.dom.upsert(env.admin, {"tenant_id": "acme", "type": "Machine", "key": "L1-M1", "attrs": {"vendor": "Y"},
                                   "if_version": 1})
    with pytest.raises(DistError):  # state changes only through transitions
        env.dom.upsert(env.admin, {"tenant_id": "acme", "type": "Machine", "key": "L1-M1",
                                   "attrs": {"state": "FAULT"}})
    ent(env, "MaintenanceRequest", "MR-1", "Machine:L1-M1", priority="high")
    with pytest.raises(DistError):
        env.dom.transition(env.admin, "MaintenanceRequest:MR-1", "DONE", tenant_id="acme")  # OPEN -> DONE illegal
    env.dom.transition(env.admin, "MaintenanceRequest:MR-1", "ASSIGNED", reason="tech1", tenant_id="acme")
    done = env.dom.transition(env.admin, "MaintenanceRequest:MR-1", "IN_PROGRESS", tenant_id="acme")
    assert done["attrs"]["state"] == "IN_PROGRESS" and len(done["attrs"]["state_history"]) == 2
    arch = env.dom.archive(env.admin, "Machine:L1-M1", reason="decommissioned", tenant_id="acme")
    assert arch["status"] == "ARCHIVED"
    hist = env.dom.history(env.admin, "Machine:L1-M1", tenant_id="acme")
    assert [h["change"] for h in hist] == ["create", "update", "archive"]
    assert env.store.scalar("SELECT COUNT(*) FROM uao_entities WHERE key='L1-M1'") == 1  # never deleted
    assert verify_chain(env.store)["ok"]


def test_relations_are_typed_and_dependency_cycles_rejected(env):
    plant(env)
    ent(env, "Process", "assembly", "Site:plant1")
    ent(env, "Process", "packing", "Site:plant1")
    rel(env, "depends_on", "Process:packing", "Process:assembly")
    with pytest.raises(DistError, match="cycle"):
        rel(env, "depends_on", "Process:assembly", "Process:packing")
    with pytest.raises(DistError):
        rel(env, "holds_role", "Machine:L1-M1", "Role:maint-tech")  # only Person holds roles
    with pytest.raises(DistError):
        rel(env, "reports_to", "Person:tech1", "Person:tech1")
    with pytest.raises(DistError, match="cycle"):
        rel(env, "reports_to", "Person:sup", "Person:tech1")
    n = env.dom.get(env.admin, "Process:assembly", tenant_id="acme")
    assert [r["type"] for r in n["incoming"]] == ["depends_on"]


def test_provenance_trust_and_fact_supersession(env):
    ent(env, "Org", "acme-co")
    ent(env, "Site", "plant1", "Org:acme-co")
    ent(env, "Line", "L1", "Site:plant1")
    ent(env, "Machine", "M1", "Line:L1")
    operator = env.user("acme", ["operator"])
    steward = env.user("acme", ["steward"])
    # an operator cannot assert "verified" trust; it is capped at "internal"
    e = env.dom.upsert(operator, {"type": "Material", "key": "steel", "attrs": {"unit": "kg"},
                                  "provenance": {"source": "erp:sim", "source_version": "v7", "trust": "verified"}})
    assert e["provenance"]["trust"] == "internal" and e["provenance"]["source"] == "erp:sim"
    e = env.dom.upsert(steward, {"type": "Material", "key": "steel", "provenance": {"source": "erp:sim",
                                                                                  "trust": "verified"}})
    assert e["provenance"]["trust"] == "verified"
    t0 = time.time()
    f1 = env.dom.record_fact(steward, {"subject": "Machine:M1", "predicate": "oee", "value": 0.81,
                                       "provenance": {"source": "mes", "trust": "verified", "observed_at": t0}})
    assert f1["outcome"] == "current"
    # lower-trust newer observation does not override the verified one
    f2 = env.dom.record_fact(operator, {"subject": "Machine:M1", "predicate": "oee", "value": 0.2,
                                        "provenance": {"source": "spreadsheet", "trust": "external",
                                                       "observed_at": t0 + 10}})
    assert f2["outcome"] == "history_lower_trust"
    # late (older) observation is kept as history
    f3 = env.dom.record_fact(steward, {"subject": "Machine:M1", "predicate": "oee", "value": 0.5,
                                       "provenance": {"source": "mes", "trust": "verified", "observed_at": t0 - 100}})
    assert f3["outcome"] == "history_late"
    f4 = env.dom.record_fact(steward, {"subject": "Machine:M1", "predicate": "oee", "value": 0.84,
                                       "provenance": {"source": "mes", "source_version": "2", "trust": "verified",
                                                      "observed_at": t0 + 20}})
    current = env.dom.facts(steward, "Machine:M1", predicate="oee")
    assert [f["value"] for f in current] == [0.84] and current[0]["fact_id"] == f4["fact_id"]
    for f in current:
        assert {"source", "source_version", "owner", "observed_at", "scope", "trust"} <= set(f)
    past = env.dom.facts(steward, "Machine:M1", predicate="oee", as_of=t0 + 5)
    assert [f["value"] for f in past] == [0.81]
    assert len(env.dom.facts(steward, "Machine:M1", history=True)) == 4
    with pytest.raises(DistError):
        env.dom.record_fact(steward, {"subject": "Machine:M1", "predicate": "x", "value": 1,
                                      "provenance": {"trust": "super"}})


def test_impact_analysis_follows_hierarchy_and_dependencies(env):
    plant(env)
    ent(env, "Machine", "L1-M2", "Line:L1")
    ent(env, "WorkOrder", "WO-1", "Line:L1", quantity=100)
    ent(env, "Delivery", "D-1", None, quantity=100)
    ent(env, "Process", "assembly", "Site:plant1")
    rel(env, "uses", "WorkOrder:WO-1", "Machine:L1-M1")
    rel(env, "fulfills", "Delivery:D-1", "WorkOrder:WO-1")
    rel(env, "uses", "Process:assembly", "Machine:L1-M2")
    res = env.dom.impact(env.admin, "Machine:L1-M1", tenant_id="acme")
    refs = {i["ref"]: i for i in res["impacted"]}
    assert set(refs) == {"WorkOrder:WO-1", "Delivery:D-1"}
    assert refs["Delivery:D-1"]["depth"] == 2 and refs["Delivery:D-1"]["via"] == "fulfills"
    line = {i["ref"] for i in env.dom.impact(env.admin, "Line:L1", tenant_id="acme")["impacted"]}
    assert {"Machine:L1-M1", "Machine:L1-M2", "WorkOrder:WO-1", "Delivery:D-1", "Process:assembly"} <= line


def test_export_import_roundtrip_is_all_or_nothing(env):
    plant(env)
    env.dom.record_fact(env.admin, {"tenant_id": "acme", "subject": "Machine:L1-M1", "predicate": "mtbf_h",
                                    "value": 420, "provenance": {"source": "cmms", "trust": "verified"}})
    bundle = env.dom.export(env.admin, tenant_id="acme")
    env.cp.create_tenant(env.admin, "beta", "Beta")
    counts = env.dom.import_(env.admin, bundle, tenant_id="beta")
    assert counts["entities"] == len(bundle["entities"]) and counts["facts"] == 1
    again = env.dom.export(env.admin, tenant_id="beta")
    strip = lambda b: sorted((e["type"], e["key"], e["parent"]) for e in b["entities"])  # noqa: E731
    assert strip(again) == strip(bundle)
    assert sorted((r["type"], r["src"], r["dst"]) for r in again["relations"]) == \
        sorted((r["type"], r["src"], r["dst"]) for r in bundle["relations"])
    # invalid bundle: nothing is written
    env.cp.create_tenant(env.admin, "gamma", "Gamma")
    bad = {"format": "uao-domain-v1", "entities": [
        {"type": "Org", "key": "g"}, {"type": "Site", "key": "s", "parent": "Org:g"},
        {"type": "Machine", "key": "m", "parent": "Site:s"}]}  # Machine cannot sit on a Site
    with pytest.raises(DistError):
        env.dom.import_(env.admin, bad, tenant_id="gamma")
    assert env.store.scalar("SELECT COUNT(*) FROM uao_entities WHERE tenant_id='gamma'") == 0


def test_tenant_isolation_and_abac_site_scope(env):
    plant(env)
    ent(env, "Site", "plant2", "Org:acme-co")
    site1 = env.dom.get(env.admin, "Site:plant1", tenant_id="acme")["entity"]["entity_id"]
    scoped = env.cp.create_principal(env.admin, tenant_id="acme", name="site1-op", roles=["operator"],
                                     attrs={"sites": [site1]})
    op1 = env.cp.authenticate(scoped["token"])
    env.dom.upsert(op1, {"type": "Line", "key": "L9", "parent": "Site:plant1"})
    with pytest.raises(Forbidden):
        env.dom.upsert(op1, {"type": "Line", "key": "L8", "parent": "Site:plant2"})
    with pytest.raises(Forbidden):
        env.dom.upsert(op1, {"type": "Material", "key": "x", "attrs": {"unit": "kg"}})  # no site = not in scope
    assert {e["site_id"] for e in env.dom.list(op1, etype="Line")} == {site1}
    viewer = env.user("acme", ["viewer"])
    with pytest.raises(Forbidden):
        env.dom.upsert(viewer, {"type": "Material", "key": "y", "attrs": {"unit": "kg"}})
    env.cp.create_tenant(env.admin, "beta", "Beta")
    other = env.user("beta", ["operator"])
    with pytest.raises(NotFound):
        env.dom.get(other, "Machine:L1-M1")
    with pytest.raises(Forbidden):
        env.dom.get(other, "Machine:L1-M1", tenant_id="acme")
    node_id, node = env.node()
    with pytest.raises(Forbidden):
        env.dom.list(node, etype="Machine")


# ---------------------------------------------------------------------------- human work items
MAINT_STEPS = [
    {"id": "repair", "kind": "human", "title": "Repair L1-M1",
     "assignee": {"role": "maint-tech", "site": "plant1"}, "escalate_after_seconds": 0.4,
     "escalation": [{"manager": True}, {"role": "maint-supervisor"}],
     "output_schema": {"type": "object", "required": ["fixed"], "properties": {"fixed": {"type": "boolean"},
                                                                              "notes": {"type": "string"}}}},
    {"id": "record", "kind": "domain", "operation": "record_fact", "depends_on": ["repair"],
     "input": {"subject": "Machine:L1-M1", "predicate": "last_repair", "value": "${repair.output.output}",
               "provenance": {"source": "uao:human-task"}}},
]


def test_human_task_shift_assignment_refusal_escalation_and_completion(env):
    p = plant(env)
    wf_id = submit(env, MAINT_STEPS)
    ht = until(env, lambda: env.hts.list(env.admin, workflow_id=wf_id))[0]
    tech1_id = env.dom.get(env.admin, "Person:tech1", tenant_id="acme")["entity"]["entity_id"]
    sup_id = env.dom.get(env.admin, "Person:sup", tenant_id="acme")["entity"]["entity_id"]
    assert ht["state"] == "OFFERED" and ht["candidates"] == [tech1_id]  # tech2 is off shift
    assert task_of(env, wf_id, "repair")["status"] == "WAITING_HUMAN"
    assert [h["htask_id"] for h in env.hts.mine(p["tech1"])] == [ht["htask_id"]]
    assert env.hts.mine(p["tech2"]) == []
    with pytest.raises(Forbidden):
        env.hts.accept(p["tech2"], ht["htask_id"])
    with pytest.raises(DistError):
        env.hts.refuse(p["tech1"], ht["htask_id"], reason="")
    env.hts.accept(p["tech1"], ht["htask_id"])
    with pytest.raises(Conflict):
        env.hts.accept(p["tech1"], ht["htask_id"])
    env.hts.refuse(p["tech1"], ht["htask_id"], reason="missing spare part")
    ht = until(env, lambda: (h := htask(env, wf_id))["level"] == 1 and h)
    assert ht["state"] == "OFFERED" and ht["candidates"] == [sup_id]  # escalated to tech1's manager
    with pytest.raises(Conflict):
        env.hts.complete(p["sup"], ht["htask_id"], {"fixed": True})  # must accept first
    env.hts.accept(p["sup"], ht["htask_id"])
    with pytest.raises(DistError):
        env.hts.complete(p["sup"], ht["htask_id"], {"fixed": "yes"})  # schema-validated output
    env.hts.complete(p["sup"], ht["htask_id"], {"fixed": True, "notes": "replaced bearing"})
    state = until(env, lambda: (w := env.cp.get_workflow(env.admin, wf_id))["status"] == "SUCCEEDED" and w)
    out = task_of(env, wf_id, "repair")["output"]
    assert out["output"] == {"fixed": True, "notes": "replaced bearing"} and out["completed_by"] == "Person:sup"
    facts = env.dom.facts(env.admin, "Machine:L1-M1", predicate="last_repair", tenant_id="acme")
    assert facts[0]["value"]["notes"] == "replaced bearing" and facts[0]["recorded_by"] == f"workflow:{wf_id}"
    events = [h["event"] for h in htask(env, wf_id)["history"]]
    assert events == ["created", "accepted", "refused", "escalated", "accepted", "completed"]
    actions = [r["action"] for r in env.store.query("SELECT action FROM uao_audit_chain ORDER BY seq")]
    for a in ("human_task.create", "human_task.accept", "human_task.refuse", "human_task.escalated",
              "human_task.complete"):
        assert a in actions
    assert verify_chain(env.store)["ok"] and state["status"] == "SUCCEEDED"


def test_unaccepted_task_escalates_on_timeout_and_accept_is_exclusive(env):
    p = plant(env)
    p["tech3"] = person(env, "tech3", team="maint-a", roles=["maint-tech"], shift="now", manager="sup")
    wf_id = submit(env, MAINT_STEPS)
    ht = until(env, lambda: env.hts.list(env.admin, workflow_id=wf_id))[0]
    assert len(ht["candidates"]) == 2
    # nobody accepts within escalate_after_seconds -> escalated to the manager level
    time.sleep(0.5)
    ht = until(env, lambda: (h := htask(env, wf_id))["level"] == 1 and h)
    sup_id = env.dom.get(env.admin, "Person:sup", tenant_id="acme")["entity"]["entity_id"]
    assert ht["candidates"] == [sup_id]
    # reassign back to the two techs' pool member and race two accepts (only one may win)
    env.hts.reassign(env.admin, ht["htask_id"], "tech1", reason="tech1 back from break")
    env.store.execute("UPDATE uao_human_tasks SET candidates_json=? WHERE htask_id=?",
                      ('["%s","%s"]' % (env.dom.get(env.admin, "Person:tech1", tenant_id="acme")["entity"]["entity_id"],
                                        env.dom.get(env.admin, "Person:tech3", tenant_id="acme")["entity"]["entity_id"]),
                       ht["htask_id"]))
    results: list[str] = []

    def go(who):
        try:
            env.hts.accept(p[who], ht["htask_id"])
            results.append("ok")
        except Conflict:
            results.append("conflict")

    threads = [threading.Thread(target=go, args=(w,)) for w in ("tech1", "tech3")]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(results) == ["conflict", "ok"]


def test_unassigned_task_picks_up_people_when_their_shift_starts(env):
    plant(env)
    steps = [{"id": "inspect", "kind": "human", "assignee": {"role": "maint-tech", "skills": ["vibration"]}}]
    wf_id = submit(env, steps)
    ht = until(env, lambda: env.hts.list(env.admin, workflow_id=wf_id))[0]
    assert ht["state"] == "UNASSIGNED" and ht["candidates"] == []
    env.dom.upsert(env.admin, {"tenant_id": "acme", "type": "Person", "key": "tech1",
                               "attrs": {"skills": ["vibration"]}})
    env.store.execute("UPDATE uao_human_tasks SET escalate_at=? WHERE htask_id=?", (time.time() - 1, ht["htask_id"]))
    ht = until(env, lambda: (h := htask(env, wf_id))["state"] == "OFFERED" and h)
    assert len(ht["candidates"]) == 1


def test_forbid_requester_and_cancel_closes_human_task(env):
    p = plant(env)
    # the requester (tech1, given submitter role via a separate principal linked to the same person) is excluded
    sub = env.cp.create_principal(env.admin, tenant_id="acme", name="tech1-submit", roles=["submitter"])
    env.dom.upsert(env.admin, {"tenant_id": "acme", "type": "Person", "key": "tech1b", "parent": "Team:maint-a",
                               "principal_id": sub["principal_id"]})
    rel(env, "holds_role", "Person:tech1b", "Role:maint-tech")
    rel(env, "works_shift", "Person:tech1b", "Shift:now")
    submitter = env.cp.authenticate(sub["token"])
    steps = [{"id": "approve-own", "kind": "human", "assignee": {"role": "maint-tech"}, "forbid_requester": True}]
    wf_id = submit(env, steps, actor=submitter)
    ht = until(env, lambda: env.hts.list(env.admin, workflow_id=wf_id))[0]
    tech1b = env.dom.get(env.admin, "Person:tech1b", tenant_id="acme")["entity"]["entity_id"]
    assert tech1b not in ht["candidates"] and len(ht["candidates"]) == 1
    with pytest.raises(Forbidden):
        env.hts.accept(env.cp.authenticate(sub["token"]), ht["htask_id"])
    env.cp.command(env.admin, wf_id, "cancel", {"reason": "test"})
    until(env, lambda: env.cp.get_workflow(env.admin, wf_id)["status"] == "CANCELED")
    assert htask(env, wf_id)["state"] == "CANCELED"
    with pytest.raises(Conflict):
        env.hts.accept(p["tech1"], ht["htask_id"])


def test_invalid_human_and_domain_step_specs_are_rejected(env):
    plant(env)
    with pytest.raises(DistError):
        submit(env, [{"id": "h", "kind": "human", "assignee": {"role": "x"}, "escalation": [{"foo": 1}]}])
    with pytest.raises(DistError):
        submit(env, [{"id": "h", "kind": "human", "assignee": {"role": "x"}, "output_schema": {"type": "nope"}}])
    with pytest.raises(DistError):
        submit(env, [{"id": "d", "kind": "domain", "operation": "drop_table", "input": {}}])
    submitter = env.user("acme", ["submitter"])
    with pytest.raises(Forbidden):
        submit(env, [{"id": "d", "kind": "domain", "operation": "adjust_inventory", "input": {}}], actor=submitter)


def test_domain_step_failure_rolls_back_partial_writes(env):
    plant(env)
    ent(env, "Material", "steel", None, unit="kg")
    ent(env, "Inventory", "steel.plant1", "Site:plant1", material="steel", quantity=10.0, unit="kg")
    ent(env, "Budget", "maint-2026", "Site:plant1", amount=1000.0, currency="EUR", spent=0.0)
    steps = [{"id": "take", "kind": "domain", "operation": "adjust_inventory",
              "input": {"ref": "Inventory:steel.plant1", "delta": -4}},
             {"id": "spend", "kind": "domain", "operation": "spend_budget", "depends_on": ["take"],
              "input": {"ref": "Budget:maint-2026", "amount": 5000}}]
    wf_id = submit(env, steps)
    state = until(env, lambda: (w := env.cp.get_workflow(env.admin, wf_id))["status"] in ("FAILED",) and w)
    spend = task_of(env, wf_id, "spend")
    assert spend["status"] == "FAILED"
    budget = env.dom.get(env.admin, "Budget:maint-2026", tenant_id="acme")["entity"]
    assert budget["attrs"]["spent"] == 0.0 and budget["version"] == 1
    inv = env.dom.get(env.admin, "Inventory:steel.plant1", tenant_id="acme")["entity"]
    assert inv["attrs"]["quantity"] == 6.0  # the earlier successful step committed exactly once
    assert state["status"] == "FAILED"


SIX = ("source", "source_version", "owner", "observed_at", "scope", "trust")


def test_six_provenance_fields_on_entities_relations_facts_and_export(env):
    """UAO-P07-102 (CR-0006 E9): every knowledge-plane record, not only facts, carries source, version, owner,
    date, scope and trust; supplied values survive storage, read-back and export, defaults are explicit, and
    malformed provenance is rejected for entities and relations as it is for facts."""
    steward = env.user("acme", ["steward"])
    prov = {"source": "erp:sim", "source_version": "v7", "owner": "team-data", "observed_at": 1_700_000_000.0,
            "scope": "site:plant1", "trust": "verified"}
    ent(env, "Org", "acme-co")
    e = env.dom.upsert(steward, {"type": "Material", "key": "steel", "name": "steel", "attrs": {"unit": "kg"},
                                 "provenance": prov})
    assert {k: e["provenance"][k] for k in SIX} == prov
    assert {k: env.dom.get(steward, "Material:steel")["entity"]["provenance"][k] for k in SIX} == prov
    r = env.dom.link(steward, {"type": "depends_on", "src": "Org:acme-co", "dst": "Material:steel",
                               "provenance": {**prov, "source": "mdm"}})
    assert {k: r["provenance"][k] for k in SIX} == {**prov, "source": "mdm"}
    env.dom.record_fact(steward, {"subject": "Material:steel", "predicate": "price", "value": 50,
                                  "provenance": {**prov, "source": "pricing"}})
    # defaults are explicit values, never missing keys
    plain = ent(env, "Site", "plant1", "Org:acme-co")
    assert set(SIX) <= set(plain["provenance"])
    assert plain["provenance"]["source"].startswith("manual:") and plain["provenance"]["scope"] == "tenant"
    assert plain["provenance"]["trust"] == "internal" and plain["provenance"]["source_version"] == ""
    bundle = env.dom.export(env.admin, tenant_id="acme")
    records = bundle["entities"] + bundle["relations"] + bundle["facts"]
    assert {"entities", "relations", "facts"} == {k for k in ("entities", "relations", "facts") if bundle[k]}
    for rec in records:
        assert set(SIX) <= set(rec["provenance"]), rec
    by_key = {x["key"]: x for x in bundle["entities"]}
    assert {k: by_key["steel"]["provenance"][k] for k in SIX} == prov
    assert bundle["relations"][0]["provenance"]["source"] == "mdm"
    assert bundle["facts"][0]["provenance"]["source"] == "pricing"
    for bad in ({"trust": "super"}, {"observed_at": "yesterday"}, {"source_version": 7}):
        with pytest.raises(DistError):
            env.dom.upsert(steward, {"type": "Material", "key": "copper", "name": "copper",
                                     "attrs": {"unit": "kg"}, "provenance": bad})
        with pytest.raises(DistError):
            env.dom.link(steward, {"type": "depends_on", "src": "Org:acme-co", "dst": "Material:steel",
                                   "provenance": bad})
