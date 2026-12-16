"""UAO-P08-004 / ADR-0032: /v1/metrics and /v1/cluster must not leak across tenants or sites.

Real control-plane HTTP routes over a real store (SQLite and PostgreSQL); no coordinator thread, so the
counts are exactly what the test submitted.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from uao.distributed.server import Replica, create_app

STEP = {"id": "s", "capability": "uao.builtin.text-normalizer", "operation": "normalize", "input": {"text": "x"}}
READERS = (["viewer"], ["operator"], ["auditor"], ["monitor"], ["admin"])


@pytest.fixture
def api(store_url, tmp_path):
    token_file = tmp_path / "admin.tok"
    replica = Replica(store_url, run_coordinator=False, replica_id="obs-test", bootstrap_token_file=str(token_file))
    with TestClient(create_app(replica)) as client:
        admin = {"Authorization": "Bearer " + token_file.read_text().strip()}
        for t in ("acme", "beta"):
            assert client.post("/v1/admin/tenants", json={"tenant_id": t, "name": t}, headers=admin).status_code == 200

        def who(tenant, roles, **attrs):
            r = client.post("/v1/admin/principals", headers=admin,
                            json={"tenant_id": tenant, "name": "p", "roles": roles, "attrs": attrs or None})
            assert r.status_code == 200, r.text
            return {"Authorization": "Bearer " + r.json()["token"]}

        # acme: one workflow on plant1, two on plant2; beta: five site-less ("*") workflows
        for tenant, site, n in (("acme", "plant1", 1), ("acme", "plant2", 2), ("beta", "*", 5)):
            sub = who(tenant, ["submitter"])
            for _ in range(n):
                r = client.post("/v1/workflows", headers=sub, json={
                    "goal": "g", "tenant_id": tenant, "steps": [{**STEP, "requirements": {"site": site}}]})
                assert r.status_code == 200, r.text
        yield client, admin, who


def _series(text: str, name: str) -> dict[str, int]:
    """{label-string: value} for one metric name."""
    out = {}
    for line in text.splitlines():
        m = re.fullmatch(rf"{name}(\{{[^}}]*\}})? (\S+)", line)
        if m:
            out[m.group(1) or ""] = int(float(m.group(2)))
    return out


def _total(text: str, name: str) -> int:
    return sum(_series(text, name).values())


def test_tenant_readers_get_only_their_tenant_and_no_infrastructure(api):
    client, _, who = api
    for roles in READERS:                                    # a tenant admin is a tenant reader too
        h = who("acme", roles)
        r = client.get("/v1/metrics", headers=h)
        assert r.status_code == 200, (roles, r.text)
        assert 'uao_metrics_scope{scope="tenant",tenant="acme"} 1' in r.text
        assert _total(r.text, "uao_workflows") == 3, roles     # not 8: beta's five are invisible
        assert _total(r.text, "uao_tasks") == 3, roles
        assert all('tenant="acme"' in k for k in _series(r.text, "uao_workflows"))
        for infra in ("uao_nodes", "uao_outbox_pending", "uao_dead_letters", "uao_partitions_owned",
                      "uao_coordinator_"):
            assert infra not in r.text, (roles, infra)
        assert client.get("/v1/cluster", headers=h).status_code == 403, roles

    beta = client.get("/v1/metrics", headers=who("beta", ["viewer"])).text
    assert _total(beta, "uao_workflows") == 5 and 'tenant="acme"' not in beta


def test_site_restricted_readers_count_only_readable_workflows(api):
    client, _, who = api
    plant1 = client.get("/v1/metrics", headers=who("acme", ["viewer"], sites=["plant1"])).text
    assert _total(plant1, "uao_workflows") == 1 and _total(plant1, "uao_tasks") == 1
    nowhere = client.get("/v1/metrics", headers=who("acme", ["operator"], sites=[])).text
    assert _total(nowhere, "uao_workflows") == 0 and _total(nowhere, "uao_tasks") == 0
    legacy_hidden = client.get("/v1/metrics", headers=who("beta", ["viewer"], sites=["plant1"])).text
    assert _total(legacy_hidden, "uao_workflows") == 0          # site-less workflows fail closed


def test_installation_wide_view_needs_an_unrestricted_platform_principal(api):
    client, admin, who = api
    monitor = who("*", ["monitor"])                            # the Prometheus identity (ADR-0032)
    for h in (admin, monitor, who("*", ["viewer"])):
        r = client.get("/v1/metrics", headers=h)
        assert r.status_code == 200
        assert 'uao_metrics_scope{scope="platform"} 1' in r.text
        assert _total(r.text, "uao_workflows") == 8 and "uao_outbox_pending" in r.text
        c = client.get("/v1/cluster", headers=h)
        assert c.status_code == 200 and "partitions" in c.json()

    restricted = who("*", ["monitor"], sites=["plant1"])     # platform principal with a site restriction
    assert client.get("/v1/cluster", headers=restricted).status_code == 403
    assert _total(client.get("/v1/metrics", headers=restricted).text, "uao_workflows") == 0  # tenant "*" has none


def test_monitor_role_grants_observability_only(api):
    client, _, who = api
    for tenant in ("*", "acme"):
        mon = who(tenant, ["monitor"])
        assert client.get("/v1/workflows?tenant_id=acme", headers=mon).status_code == 403
        assert client.get("/v1/audit", headers=mon).status_code == 403
        assert client.post("/v1/workflows", headers=mon, json={
            "goal": "g", "tenant_id": "acme", "steps": [STEP]}).status_code == 403
        assert client.get("/v1/admin/tenants", headers=mon).status_code == 403
        assert client.get("/v1/nodes", headers=mon).status_code == 403
        assert client.get("/v1/approvals", headers=mon).status_code == 403
        assert client.get("/v1/capabilities", headers=mon).status_code == 403
        assert client.get("/v1/whoami", headers=mon).status_code == 200
    # monitor combined with a data role keeps that role's normal reads (no hidden widening or narrowing)
    both = who("acme", ["monitor", "viewer"])
    assert client.get("/v1/workflows", headers=both).status_code == 200


def test_other_roles_and_anonymous_callers_are_refused(api):
    client, _, who = api
    assert client.get("/v1/metrics").status_code == 401
    assert client.get("/v1/cluster").status_code == 401
    for roles in (["submitter"], ["approver"], ["steward"]):
        h = who("acme", roles)
        assert client.get("/v1/metrics", headers=h).status_code == 403, roles
        assert client.get("/v1/cluster", headers=h).status_code == 403, roles
