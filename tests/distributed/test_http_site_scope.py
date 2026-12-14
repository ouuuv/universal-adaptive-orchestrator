"""ABAC site scope over the real control-plane HTTP routes (ADR-0025), SQLite and PostgreSQL.

In-process FastAPI app over a real store; no coordinator thread (only the read/write paths are under test).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from uao.distributed.server import Replica, create_app

STEP = {"id": "s", "capability": "uao.builtin.text-normalizer", "operation": "normalize", "input": {"text": "x"}}


@pytest.fixture
def api(store_url, tmp_path):
    token_file = tmp_path / "admin.tok"
    replica = Replica(store_url, run_coordinator=False, replica_id="http-test", bootstrap_token_file=str(token_file))
    with TestClient(create_app(replica)) as client:
        admin = {"Authorization": "Bearer " + token_file.read_text().strip()}
        assert client.post("/v1/admin/tenants", json={"tenant_id": "acme", "name": "Acme"}, headers=admin).status_code == 200

        def who(roles, **attrs):
            r = client.post("/v1/admin/principals", headers=admin,
                            json={"tenant_id": "acme", "name": "p", "roles": roles, "attrs": attrs or None})
            assert r.status_code == 200, r.text
            return {"Authorization": "Bearer " + r.json()["token"]}

        yield client, admin, who


def test_site_scope_on_workflow_and_audit_routes(api):
    client, admin, who = api
    submitter = who(["submitter"])
    ids = {}
    for site in ("plant1", "plant2", "*"):
        r = client.post("/v1/workflows", headers=submitter,
                        json={"goal": f"g-{site}", "tenant_id": "acme", "steps": [{**STEP, "requirements": {"site": site}}]})
        assert r.status_code == 200, r.text
        ids[site] = r.json()["workflow_id"]

    op1 = who(["operator", "auditor"], sites=["plant1"])
    assert [w["workflow_id"] for w in client.get("/v1/workflows", headers=op1).json()] == [ids["plant1"]]
    assert client.get(f"/v1/workflows/{ids['plant1']}", headers=op1).status_code == 200
    for hidden in (ids["plant2"], ids["*"]):
        for path in (f"/v1/workflows/{hidden}", f"/v1/workflows/{hidden}/events", f"/v1/workflows/{hidden}/trace",
                     f"/v1/workflows/{hidden}/trace/otlp"):
            assert client.get(path, headers=op1).status_code == 404, path
        assert client.post(f"/v1/workflows/{hidden}/commands", headers=op1, json={"kind": "pause"}).status_code == 404
    assert client.get("/v1/workflows/wf_does_not_exist", headers=op1).status_code == 404

    audit = client.get("/v1/audit", headers=op1).json()
    assert audit and {(r["resource_type"], r["resource_id"]) for r in audit} == {("workflow", ids["plant1"])}
    full = client.get("/v1/audit", headers=admin).json()
    assert {r["resource_id"] for r in full if r["resource_type"] == "workflow"} == set(ids.values())

    sub1 = who(["submitter"], sites=["plant1"])
    r = client.post("/v1/workflows", headers=sub1,
                    json={"goal": "g", "tenant_id": "acme", "steps": [{**STEP, "requirements": {"site": "plant2"}}]})
    assert r.status_code == 403 and r.json()["error"]["detail"] == {"sites": ["plant2"]}
