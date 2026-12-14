"""End-to-end enterprise and factory scenarios on a real cluster (control-plane process + worker process).

* Enterprise: budget check -> finance approval (human, requester excluded) -> ERP purchase order (non-idempotent,
  response dropped after commit -> reconciled, measured once at the ERP) -> budget spend -> shift-aware warehouse
  receipt (human) -> ERP goods receipt -> inventory -> invoice (three-way match) -> payment (approval-gated) ->
  provenance-tagged fact.
* Factory: OT read through the separate gateway -> Alarm + fact with OT provenance -> MaintenanceRequest ->
  technician human task (refusal -> escalation to manager) -> QualityCase inspection -> approval-gated advisory
  setpoint (the approval id reaches the gateway audit) -> Delivery. A second write under E-stop is refused by the
  plant's own interlock.

Runs on SQLite and PostgreSQL. The ERP and plant are simulators; no real systems are contacted.
"""

from __future__ import annotations

import time

import pytest
import requests

from harness import wait_until
from uao.distributed.builtin_manifests import ot_gateway_manifest
from uao.ot.gateway import Gateway, serve, sha256_hex
from uao.ot.plant import Plant, PlantConsole, PlantRunner
from uao.security.approval_grant import generate_key_file
from uao.sim.erp import erp_manifest, serve_erp

ERP_TOKEN, ERP_ADMIN = "erp-test-token", "erp-test-admin"
OT_TOKEN, OT_AUDIT = "ot-test-token", "ot-test-audit"


def hhmm(t: float) -> str:
    g = time.gmtime(t)
    return f"{g.tm_hour:02d}:{g.tm_min:02d}"


class World:
    def __init__(self, api) -> None:
        self.api = api
        self.tokens: dict[str, str] = {}

    def ent(self, etype, key, parent=None, **attrs):
        return self.api.post("/v1/domain/entities", {"tenant_id": "acme", "type": etype, "key": key, "name": key,
                                                     "parent": parent, "attrs": attrs})

    def rel(self, rtype, src, dst):
        return self.api.post("/v1/domain/relations", {"tenant_id": "acme", "type": rtype, "src": src, "dst": dst})

    def person(self, key, *, parent, principal_roles, roles=(), shift="now", manager=None):
        pr = self.api.post("/v1/admin/principals", {"tenant_id": "acme", "name": key, "roles": principal_roles})
        self.tokens[key] = pr["token"]
        self.api.post("/v1/domain/entities", {"tenant_id": "acme", "type": "Person", "key": key, "name": key,
                                              "parent": parent, "principal_id": pr["principal_id"]})
        for r in roles:
            self.rel("holds_role", f"Person:{key}", f"Role:{r}")
        if shift:
            self.rel("works_shift", f"Person:{key}", f"Shift:{shift}")
        if manager:
            self.rel("reports_to", f"Person:{key}", f"Person:{manager}")

    def as_(self, key):
        from harness import Api

        return Api(self.api.urls, self.tokens[key])

    def activate(self, manifest):
        self.api.post("/v1/capabilities", {"manifest": manifest, "tenant_id": "acme"})
        for target in ("quarantined", "inspected", "tested", "approved", "active"):
            self.api.post(f"/v1/capabilities/{manifest['capability_id']}/transition", {"target": target})


def task(api, wf_id, step):
    return next(t for t in api.workflow(wf_id)["tasks"] if t["step_id"] == step)


def wait_task(api, wf_id, step, status, timeout=40):
    return wait_until(lambda: (t := task(api, wf_id, step))["status"] == status and t, timeout,
                      msg=f"{step} -> {status}")


def htask_for(api, wf_id, step):
    def find():
        task_id = task(api, wf_id, step)["task_id"]
        for h in api.get(f"/v1/human-tasks?workflow_id={wf_id}"):
            if h["task_id"] == task_id and h["state"] in ("OFFERED", "UNASSIGNED"):
                return h
        return None
    try:
        return wait_until(find, 40, msg=f"human task {step}")
    except AssertionError:
        tasks = [(t["step_id"], t["status"], t.get("error")) for t in api.workflow(wf_id)["tasks"]]
        raise AssertionError(f"human task {step} not offered; tasks={tasks}") from None


def approve(world, approvers, wf_id, step):
    """Each approver decides in turn; only the last decision may complete the approval."""
    approvers = [approvers] if isinstance(approvers, str) else list(approvers)
    t = wait_task(world.api, wf_id, step, "WAITING_APPROVAL")
    first = world.as_(approvers[0])
    appr = wait_until(lambda: next((a for a in first.get("/v1/approvals") if a["task_id"] == t["task_id"]), None),
                      20, msg="approval visible")
    for i, who in enumerate(approvers):
        res = world.as_(who).post(f"/v1/approvals/{appr['approval_id']}/decide",
                                  {"decision": "approve", "scope_hash": appr["scope_hash"]})
        assert res["status"] == ("APPROVED" if i == len(approvers) - 1 else "PENDING"), (who, res)
    return appr


@pytest.fixture
def erp():
    server, state = serve_erp(ERP_TOKEN, ERP_ADMIN)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    yield url, state
    server.shutdown()


@pytest.fixture
def ot(tmp_path):
    plant = Plant({"L1": ["M1"]})
    runner = PlantRunner(plant, speedup=1.0)
    runner.start()
    # ADR-0027: the control plane signs approval grants; the gateway holds only the public key
    key = generate_key_file(tmp_path / "approval-signing.key")
    gw = Gateway({"gateway_id": "gw-plant1", "site": "plant1", "mode": "advisory-write",
                  "approval_public_keys": {key["kid"]: key["public_key"]},
                  "clients": [{"name": "uao", "token_sha256": sha256_hex(OT_TOKEN), "scopes": ["read", "write"]},
                              {"name": "auditor", "token_sha256": sha256_hex(OT_AUDIT), "scopes": ["audit"]}],
                  "read_allowlist": ["L1.M1.*"],
                  "write_allowlist": [{"tag": "L1.M1.speed_setpoint", "min": 100, "max": 1200, "max_step": 300}],
                  "min_write_interval_seconds": 1, "audit_path": str(tmp_path / "ot-audit.jsonl")}, plant)
    gw.test_signing_key_file = key["key_file"]
    server = serve(gw)
    yield f"http://127.0.0.1:{server.server_address[1]}", gw, plant, PlantConsole(plant)
    server.shutdown()
    runner.stop()


def _cluster(make_cluster, *ports, pool="default", signing_key_file=None):
    env = {"UAO_EGRESS_ALLOWLIST": ",".join(f"127.0.0.1:{p}" for p in ports), "UAO_ERP_TOKEN": ERP_TOKEN,
           "UAO_OT_GATEWAY_TOKEN": OT_TOKEN}
    if signing_key_file:
        env["UAO_APPROVAL_SIGNING_KEY_FILE"] = signing_key_file
    cluster = make_cluster(1, env=env)
    api = cluster.api()
    api.post("/v1/admin/tenants", {"tenant_id": "acme", "name": "Acme"})
    # the OT gateway capability serves site "plant1": its worker must sit at that site (ADR-0023 routing)
    extra = {"site": "plant1"} if pool == "ot-gateway" else {}
    cluster.start_worker("w1", slots=4, pool=pool, trust="high" if pool == "ot-gateway" else "standard", **extra)
    return cluster, api


# ------------------------------------------------------------------------------------------- enterprise
def test_enterprise_procure_to_pay(make_cluster, erp):
    erp_url, erp_state = erp
    cluster, api = _cluster(make_cluster, int(erp_url.rsplit(":", 1)[1]))
    w = World(api)
    t = time.time()
    w.ent("Org", "acme-co")
    w.ent("Site", "hq", "Org:acme-co", kind="warehouse")
    w.ent("Department", "finance", "Site:hq")
    w.ent("Department", "warehouse", "Site:hq")
    w.ent("Role", "finance-controller", "Org:acme-co")
    w.ent("Role", "wh-clerk", "Org:acme-co")
    w.ent("Shift", "now", "Site:hq", start=hhmm(t - 7200), end=hhmm(t + 7200))
    w.ent("Shift", "later", "Site:hq", start=hhmm(t + 3 * 3600), end=hhmm(t + 5 * 3600))
    w.ent("Budget", "ops-q4", "Department:finance", amount=10000, currency="SAR", spent=0)
    w.ent("Material", "steel", unit="kg")
    w.ent("Supplier", "SUP-1", approved=True)
    w.ent("Inventory", "hq-steel", "Site:hq", material="steel", quantity=10, unit="kg", reorder_point=5)
    # the requester also holds the finance role: forbid_requester must still exclude them
    w.person("requester", parent="Department:finance", principal_roles=["submitter", "operator", "worker"],
             roles=["finance-controller"])
    w.person("fin", parent="Department:finance", principal_roles=["approver", "worker"], roles=["finance-controller"])
    w.person("clerk1", parent="Department:warehouse", principal_roles=["worker"], roles=["wh-clerk"])
    w.person("clerk2", parent="Department:warehouse", principal_roles=["worker"], roles=["wh-clerk"], shift="later")
    w.activate(erp_manifest("acme.erp", erp_url))
    # the ERP commits the purchase order but the response is lost -> unknown outcome -> reconcile
    requests.post(erp_url + "/_sim/faults", json={"drop_after_commit": 1},
                  headers={"Authorization": f"Bearer {ERP_ADMIN}"}, timeout=5)

    steps = [
        {"id": "budget", "kind": "domain", "operation": "check_budget", "input": {"ref": "Budget:ops-q4",
                                                                                  "amount": 2500}},
        {"id": "fin_approve", "kind": "human", "depends_on": ["budget"], "title": "Approve PO for 50 kg steel",
         "assignee": {"role": "finance-controller"}, "forbid_requester": True,
         "output_schema": {"type": "object", "required": ["approved"],
                           "properties": {"approved": {"type": "boolean"}, "note": {"type": "string"}}}},
        {"id": "po", "capability": "acme.erp", "operation": "create_po", "depends_on": ["fin_approve"],
         "input": {"supplier": "SUP-1", "material": "steel", "quantity": 50, "unit_price": 50,
                   "department": "procurement"}},
        {"id": "spend", "kind": "domain", "operation": "spend_budget", "depends_on": ["po"],
         "input": {"ref": "Budget:ops-q4", "amount": "${po.output.total}", "reason": "${po.output.po_id}"}},
        {"id": "receipt_check", "kind": "human", "depends_on": ["po"], "title": "Count delivered steel",
         "assignee": {"role": "wh-clerk", "site": "hq"},
         "output_schema": {"type": "object", "required": ["quantity"],
                           "properties": {"quantity": {"type": "number"}, "damaged": {"type": "boolean"}}}},
        {"id": "receive", "capability": "acme.erp", "operation": "receive", "depends_on": ["receipt_check"],
         "input": {"po_id": "${po.output.po_id}", "quantity": "${receipt_check.output.output.quantity}"}},
        {"id": "stock", "kind": "domain", "operation": "adjust_inventory", "depends_on": ["receive"],
         "input": {"ref": "Inventory:hq-steel", "delta": "${receipt_check.output.output.quantity}",
                   "reason": "${receive.output.receipt_id}"}},
        {"id": "invoice", "capability": "acme.erp", "operation": "invoice", "depends_on": ["receive"],
         "input": {"po_id": "${po.output.po_id}"}},
        {"id": "pay", "capability": "acme.erp", "operation": "pay", "depends_on": ["invoice", "spend"],
         "input": {"invoice_id": "${invoice.output.invoice_id}"}},
        {"id": "record", "kind": "domain", "operation": "record_fact", "depends_on": ["pay"],
         "input": {"subject": "Supplier:SUP-1", "predicate": "last_payment", "value": "${pay.output.payment_id}",
                   "provenance": {"source": "erp:acme.erp", "trust": "internal"}}},
    ]
    req = w.as_("requester")
    wf_id = req.post("/v1/workflows", {"goal": "procure steel", "tenant_id": "acme", "steps": steps})["workflow_id"]

    ht = htask_for(api, wf_id, "fin_approve")
    fin_id = api.get("/v1/domain/entities/Person:fin?tenant_id=acme")["entity"]["entity_id"]
    assert ht["candidates"] == [fin_id]  # requester excluded although they hold the role
    assert req.request("POST", f"/v1/human-tasks/{ht['htask_id']}/accept", {}, expect=403)
    fin = w.as_("fin")
    fin.post(f"/v1/human-tasks/{ht['htask_id']}/accept")
    fin.post(f"/v1/human-tasks/{ht['htask_id']}/complete", {"output": {"approved": True, "note": "within budget"}})

    ht = htask_for(api, wf_id, "receipt_check")
    clerk1_id = api.get("/v1/domain/entities/Person:clerk1?tenant_id=acme")["entity"]["entity_id"]
    assert ht["candidates"] == [clerk1_id]  # clerk2 is off shift
    assert w.as_("clerk2").get("/v1/human-tasks/mine") == []
    c1 = w.as_("clerk1")
    c1.post(f"/v1/human-tasks/{ht['htask_id']}/accept")
    c1.post(f"/v1/human-tasks/{ht['htask_id']}/complete", {"output": {"quantity": 50, "damaged": False}})

    approve(w, "fin", wf_id, "pay")
    wf = api.wait_workflow(wf_id, timeout=90)

    # measured at the ERP: exactly one PO, one receipt, one invoice, one payment
    state = requests.get(erp_url + "/_sim/state", headers={"Authorization": f"Bearer {ERP_ADMIN}"}, timeout=5).json()
    assert [len(state[k]) for k in ("purchase_orders", "receipts", "invoices", "payments")] == [1, 1, 1, 1]
    po = state["purchase_orders"][0]
    assert po["status"] == "RECEIVED" and po["total"] == 2500
    assert state["invoices"][0]["status"] == "PAID"
    po_task = task(api, wf_id, "po")
    assert po_task["output"]["reconciled"] is True and po_task["output"]["po_id"] == po["po_id"]
    budget = api.get("/v1/domain/entities/Budget:ops-q4?tenant_id=acme")["entity"]
    assert budget["attrs"]["spent"] == 2500
    inv = api.get("/v1/domain/entities/Inventory:hq-steel?tenant_id=acme")["entity"]
    assert inv["attrs"]["quantity"] == 60
    facts = api.get("/v1/domain/entities/Supplier:SUP-1/facts?predicate=last_payment&tenant_id=acme")
    assert facts[0]["value"] == state["payments"][0]["payment_id"] and facts[0]["source"] == "erp:acme.erp"
    assert wf["status"] == "SUCCEEDED"
    events = [e["type"] for e in api.get(f"/v1/workflows/{wf_id}/events")]
    assert any("reconcil" in e for e in events), events


def test_enterprise_budget_exceeded_stops_before_any_erp_call(make_cluster, erp):
    erp_url, erp_state = erp
    cluster, api = _cluster(make_cluster, int(erp_url.rsplit(":", 1)[1]))
    w = World(api)
    w.ent("Org", "acme-co")
    w.ent("Budget", "tiny", "Org:acme-co", amount=100, currency="SAR")
    w.activate(erp_manifest("acme.erp", erp_url))
    steps = [{"id": "budget", "kind": "domain", "operation": "check_budget", "input": {"ref": "Budget:tiny",
                                                                                       "amount": 2500}},
             {"id": "po", "capability": "acme.erp", "operation": "create_po", "depends_on": ["budget"],
              "input": {"supplier": "SUP-1", "material": "steel", "quantity": 50, "unit_price": 50}}]
    wf_id = api.post("/v1/workflows", {"goal": "g", "tenant_id": "acme", "steps": steps})["workflow_id"]
    wf = api.wait_workflow(wf_id, statuses=("FAILED",), timeout=40)
    budget = next(t for t in wf["tasks"] if t["step_id"] == "budget")
    assert "DOMAIN_" in str(budget.get("error")) and "budget exceeded" in str(budget.get("error"))
    assert erp_state.purchase_orders == {}


# ------------------------------------------------------------------------------------------- factory
def test_factory_alarm_to_maintenance_quality_setpoint_delivery(make_cluster, ot):
    gw_url, gw, plant, console = ot
    cluster, api = _cluster(make_cluster, int(gw_url.rsplit(":", 1)[1]), pool="ot-gateway",
                            signing_key_file=gw.test_signing_key_file)
    w = World(api)
    t = time.time()
    w.ent("Org", "acme-co")
    w.ent("Site", "plant1", "Org:acme-co", kind="plant")
    w.ent("Department", "maintenance", "Site:plant1")
    w.ent("Department", "quality", "Site:plant1")
    w.ent("Line", "L1", "Site:plant1")
    w.ent("Machine", "L1-M1", "Line:L1", criticality="high", ot_tags=["L1.M1.temperature", "L1.M1.speed_setpoint"])
    for r in ("maint-tech", "maint-supervisor", "quality-inspector"):
        w.ent("Role", r, "Org:acme-co")
    w.ent("Shift", "now", "Site:plant1", start=hhmm(t - 7200), end=hhmm(t + 7200))
    w.person("sup", parent="Department:maintenance", principal_roles=["worker", "approver", "site_owner"],
             roles=["maint-supervisor"])
    w.person("safety", parent="Site:plant1", principal_roles=["worker", "safety_officer"])
    w.person("tech1", parent="Department:maintenance", principal_roles=["worker"], roles=["maint-tech"],
             manager="sup")
    w.person("qa1", parent="Department:quality", principal_roles=["worker"], roles=["quality-inspector"])
    w.activate(ot_gateway_manifest("acme.ot.plant1", gw_url, site="plant1"))
    console.wear_bearing("L1.M1", 15.0)  # bearing wear: temperature rises but stays below the trip limit

    steps = [
        {"id": "read", "capability": "acme.ot.plant1", "operation": "read_tags",
         "input": {"tags": ["L1.M1.temperature", "L1.M1.vibration", "L1.M1.state"]}},
        {"id": "fact", "kind": "domain", "operation": "record_fact", "depends_on": ["read"],
         "input": {"subject": "Machine:L1-M1", "predicate": "vibration", "value": "${read.output.flat.L1_M1_vibration}",
                   "provenance": {"source": "ot:gw-plant1", "trust": "internal"}}},
        {"id": "alarm", "kind": "domain", "operation": "upsert_entity", "depends_on": ["read"],
         "input": {"type": "Alarm", "key": "L1-M1-VIB", "parent": "Machine:L1-M1",
                   "attrs": {"severity": "warning", "code": "VIBRATION_HIGH", "tag": "L1.M1.vibration",
                             "value": "${read.output.flat.L1_M1_vibration}"}}},
        {"id": "mreq", "kind": "domain", "operation": "upsert_entity", "depends_on": ["alarm"],
         "input": {"type": "MaintenanceRequest", "key": "MR-1", "parent": "Machine:L1-M1",
                   "attrs": {"priority": "high", "symptom": "bearing vibration"}}},
        {"id": "mr_assigned", "kind": "domain", "operation": "transition", "depends_on": ["mreq"],
         "input": {"ref": "MaintenanceRequest:MR-1", "state": "ASSIGNED"}},
        {"id": "repair", "kind": "human", "depends_on": ["mr_assigned"], "title": "Replace L1-M1 bearing",
         "assignee": {"role": "maint-tech", "site": "plant1"}, "escalate_after_seconds": 30,
         "escalation": [{"manager": True}],
         "output_schema": {"type": "object", "required": ["fixed"],
                           "properties": {"fixed": {"type": "boolean"}, "notes": {"type": "string"}}}},
        {"id": "mr_progress", "kind": "domain", "operation": "transition", "depends_on": ["repair"],
         "input": {"ref": "MaintenanceRequest:MR-1", "state": "IN_PROGRESS"}},
        {"id": "mr_done", "kind": "domain", "operation": "transition", "depends_on": ["mr_progress"],
         "input": {"ref": "MaintenanceRequest:MR-1", "state": "DONE", "reason": "${repair.output.output.notes}"}},
        {"id": "qc", "kind": "domain", "operation": "upsert_entity", "depends_on": ["mr_done"],
         "input": {"type": "QualityCase", "key": "QC-1", "parent": "Line:L1", "attrs": {"defects": 0}}},
        {"id": "qc_inspecting", "kind": "domain", "operation": "transition", "depends_on": ["qc"],
         "input": {"ref": "QualityCase:QC-1", "state": "INSPECTING"}},
        {"id": "inspect", "kind": "human", "depends_on": ["qc_inspecting"], "title": "Inspect first parts",
         "assignee": {"role": "quality-inspector"},
         "output_schema": {"type": "object", "required": ["disposition"],
                           "properties": {"disposition": {"enum": ["release", "rework", "scrap"]}}}},
        {"id": "qc_release", "kind": "domain", "operation": "transition", "depends_on": ["inspect"],
         "input": {"ref": "QualityCase:QC-1", "state": "RELEASED"}},
        {"id": "setpoint", "capability": "acme.ot.plant1", "operation": "write_setpoint", "depends_on": ["qc_release"],
         "input": {"tag": "L1.M1.speed_setpoint", "value": 800, "reason": "resume after bearing replacement"}},
        {"id": "delivery", "kind": "domain", "operation": "upsert_entity", "depends_on": ["setpoint"],
         "input": {"type": "Delivery", "key": "D-1", "parent": "Site:plant1", "attrs": {"quantity": 100}}},
        {"id": "shipped", "kind": "domain", "operation": "transition", "depends_on": ["delivery"],
         "input": {"ref": "Delivery:D-1", "state": "SHIPPED"}},
    ]
    wf_id = api.post("/v1/workflows", {"goal": "handle vibration alarm", "tenant_id": "acme",
                                       "steps": steps})["workflow_id"]

    ht = htask_for(api, wf_id, "repair")
    tech = w.as_("tech1")
    tech.post(f"/v1/human-tasks/{ht['htask_id']}/accept")
    tech.post(f"/v1/human-tasks/{ht['htask_id']}/refuse", {"reason": "not qualified for this bearing type"})
    sup_id = api.get("/v1/domain/entities/Person:sup?tenant_id=acme")["entity"]["entity_id"]
    ht = wait_until(lambda: (h := api.get(f"/v1/human-tasks/{ht['htask_id']}"))["level"] == 1 and h, 30,
                    msg="escalated to manager")
    assert ht["candidates"] == [sup_id]
    sup = w.as_("sup")
    sup.post(f"/v1/human-tasks/{ht['htask_id']}/accept")
    sup.post(f"/v1/human-tasks/{ht['htask_id']}/complete", {"output": {"fixed": True, "notes": "bearing replaced"}})
    console.wear_bearing("L1.M1", 0.0)

    ht = htask_for(api, wf_id, "inspect")
    qa = w.as_("qa1")
    qa.post(f"/v1/human-tasks/{ht['htask_id']}/accept")
    qa.post(f"/v1/human-tasks/{ht['htask_id']}/complete", {"output": {"disposition": "release"}})

    assert plant.machines["L1.M1"].speed_setpoint == 600.0  # nothing written before the approval
    # one approver is not enough, and the same role twice is not enough: site owner + safety officer
    appr = approve(w, ["sup", "safety"], wf_id, "setpoint")
    wf = api.wait_workflow(wf_id, timeout=90)
    assert plant.machines["L1.M1"].speed_setpoint == 800.0
    writes = [r for r in gw.audit.records if r["action"] == "POST /ot/v1/write" and r["outcome"] == "allowed"]
    assert len(writes) == 1 and writes[0]["detail"]["approval_ref"] == appr["approval_id"]
    assert gw.audit.verify()["ok"]
    alarm = api.get("/v1/domain/entities/Alarm:L1-M1-VIB?tenant_id=acme")["entity"]
    assert alarm["attrs"]["state"] == "RAISED" and alarm["attrs"]["value"] > 1.0
    facts = api.get("/v1/domain/entities/Machine:L1-M1/facts?predicate=vibration&tenant_id=acme")
    assert facts[0]["source"] == "ot:gw-plant1" and facts[0]["trust"] == "internal"
    for ref, state in (("MaintenanceRequest:MR-1", "DONE"), ("QualityCase:QC-1", "RELEASED"),
                       ("Delivery:D-1", "SHIPPED")):
        assert api.get(f"/v1/domain/entities/{ref}?tenant_id=acme")["entity"]["attrs"]["state"] == state
    impact = api.get("/v1/domain/entities/Machine:L1-M1/impact?tenant_id=acme")
    assert impact  # the machine's impact set is computable from the graph
    assert wf["status"] == "SUCCEEDED"


def test_factory_setpoint_refused_by_plant_interlock(make_cluster, ot):
    gw_url, gw, plant, console = ot
    cluster, api = _cluster(make_cluster, int(gw_url.rsplit(":", 1)[1]), pool="ot-gateway",
                            signing_key_file=gw.test_signing_key_file)
    w = World(api)
    for name, roles in (("owner1", ["site_owner"]), ("owner2", ["site_owner"]), ("safety", ["safety_officer"])):
        w.tokens[name] = api.post("/v1/admin/principals", {"tenant_id": "acme", "name": name, "roles": roles})["token"]
    w.activate(ot_gateway_manifest("acme.ot.plant1", gw_url, site="plant1"))
    console.press_estop("L1.M1")  # a person on the shop floor pressed the E-stop
    wf_id = api.post("/v1/workflows", {"goal": "g", "tenant_id": "acme", "steps": [
        {"id": "setpoint", "capability": "acme.ot.plant1", "operation": "write_setpoint", "max_attempts": 1,
         "input": {"tag": "L1.M1.speed_setpoint", "value": 700}}]})["workflow_id"]
    # two site owners do not satisfy the role quorum; the safety officer completes it
    approve(w, ["owner1", "owner2", "safety"], wf_id, "setpoint")
    wf = api.wait_workflow(wf_id, statuses=("FAILED",), timeout=60)
    assert "PLANT_REFUSED" in str(wf["tasks"][0].get("error"))
    assert plant.machines["L1.M1"].speed_setpoint == 600.0 and plant.read("L1.M1.state") == "STOPPED"
    denied = [r for r in gw.audit.records if r.get("code") == "PLANT_REFUSED"]
    assert len(denied) == 1  # a refused write is final: not retried
    # UAO cannot release the E-stop: there is no such operation, and the gateway rejects command endpoints
    r = requests.post(gw_url + "/ot/v1/command/release_estop", json={"machine": "L1.M1"},
                      headers={"Authorization": f"Bearer {OT_TOKEN}"}, timeout=5)
    assert r.status_code == 403 and plant.machines["L1.M1"].estop is True
    # OT steps cannot be routed to a general-purpose pool
    bad = api.request("POST", "/v1/workflows", {"goal": "g", "tenant_id": "acme", "steps": [
        {"id": "r", "capability": "acme.ot.plant1", "operation": "read_tags", "input": {"tags": ["L1.M1.state"]},
         "requirements": {"pool": "default"}}]}, expect=None)
    assert "ot-gateway" in str(bad)
