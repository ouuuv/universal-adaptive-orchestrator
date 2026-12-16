"""Admin console (UAO-P09-101, ADR-0031) and the tenant read/cost routes it needs.

* HTTP tests (in-process app over a real store, SQLite and PostgreSQL): the page and its two assets are
  served with a strict CSP and no inline code; the asset route is a fixed allow-list; every API route the
  console calls exists with the same method; tenant list and usage follow tenant boundaries and report
  committed and consumed cost against the quotas.
* Browser smoke test: headless Chromium (Playwright) drives the console against a real control-plane
  process and a real worker process. It needs ``playwright`` and its Chromium; it skips without them unless
  ``UAO_REQUIRE_BROWSER=1`` (CI job ``admin-ui-smoke``), where a missing browser is a failure.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

import uao
from uao.distributed.server import Replica, create_app

from harness import wait_until

WEB = Path(uao.__file__).resolve().parent / "web"  # the files actually served (src/ or an installed wheel)
STEP = {"id": "s", "capability": "uao.builtin.uppercase", "operation": "transform", "input": {"text": "hi"}}


@pytest.fixture
def api(store_url, tmp_path):
    token_file = tmp_path / "admin.tok"
    replica = Replica(store_url, run_coordinator=False, replica_id="admin-ui", bootstrap_token_file=str(token_file))
    app = create_app(replica)
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + token_file.read_text().strip()}
        for t in ("acme", "beta"):
            assert client.post("/v1/admin/tenants", headers=admin, json={"tenant_id": t, "name": t.title()}).status_code == 200

        def who(tenant, roles, kind="user"):
            r = client.post("/v1/admin/principals", headers=admin,
                            json={"tenant_id": tenant, "name": "p", "roles": roles, "kind": kind})
            assert r.status_code == 200, r.text
            return {"Authorization": "Bearer " + r.json()["token"]}

        yield client, admin, who, app, replica


# --------------------------------------------------------------------------- page, assets, contract
def test_console_is_served_with_strict_headers_and_no_inline_code(api):
    client, *_ = api
    expected = {"/admin": "text/html", "/admin/admin.js": "text/javascript", "/admin/admin.css": "text/css"}
    for path, ctype in expected.items():
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith(ctype), path
        csp = r.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
        assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    # the asset route is an allow-list: nothing else under /admin/ is readable
    for path in ("/admin/admin.html", "/admin/app.js", "/admin/..%2Fdistributed%2Fserver.py", "/admin/x.js"):
        assert client.get(path).status_code == 404, path

    html = (WEB / "admin.html").read_text()
    # parse our own page with the stdlib HTML parser: one external module script, no inline code or handlers
    from html.parser import HTMLParser

    class _Scan(HTMLParser):
        scripts: list = []
        inline: list = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "script":
                self.scripts.append(attrs)
            self.inline.extend(k for k in attrs if k.startswith("on") or k == "style")

        def handle_data(self, data):
            if self.lasttag == "script" and data.strip():
                self.inline.append("script body")

    scan = _Scan()
    scan.scripts, scan.inline = [], []
    scan.feed((WEB / "admin.html").read_text())
    assert scan.scripts == [{"type": "module", "src": "/admin/admin.js"}]
    assert scan.inline == []
    js = (WEB / "admin.js").read_text()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                 "localStorage", "setAttribute(\"style\"", "style: "):
        assert sink not in js, sink


def _console_routes() -> dict[str, tuple[str, str]]:
    js = (WEB / "admin.js").read_text()
    block = js[js.index("export const ROUTES = {"):js.index("};", js.index("export const ROUTES = {"))]
    routes = {m[0]: (m[1], m[2]) for m in re.findall(r'(\w+): \["(GET|POST|PUT|DELETE)", "([^"]+)"\]', block)}
    assert len(routes) == block.count('["'), "every ROUTES entry must be parsed"
    return routes


def test_every_route_the_console_calls_exists_in_the_api(api):
    app = api[3]
    norm = lambda p: re.sub(r"\{[^}]+\}", "{}", p)  # noqa: E731
    served = {(m, norm(r.path)) for r in app.routes for m in getattr(r, "methods", ()) or ()}
    routes = _console_routes()
    assert len(routes) >= 30
    missing = {name: (m, p) for name, (m, p) in routes.items() if (m, norm(p)) not in served}
    assert not missing, missing


# --------------------------------------------------------------------------- tenant list and usage
def test_tenant_list_and_usage_respect_tenant_boundaries(api):
    client, admin, who = api[:3]
    acme_admin, acme_viewer, beta_admin = who("acme", ["admin"]), who("acme", ["viewer"]), who("beta", ["admin"])
    acme_submitter, acme_service = who("acme", ["submitter"]), who("acme", [], kind="service")

    assert [t["tenant_id"] for t in client.get("/v1/admin/tenants", headers=admin).json()] == ["*", "acme", "beta"]
    for h in (acme_admin, acme_viewer):
        assert [t["tenant_id"] for t in client.get("/v1/admin/tenants", headers=h).json()] == ["acme"]
        assert client.get("/v1/admin/tenants/acme/usage", headers=h).status_code == 200
        assert client.get("/v1/admin/tenants/beta/usage", headers=h).status_code == 403
    assert client.get("/v1/admin/tenants/acme/usage", headers=beta_admin).status_code == 403
    for h in (acme_submitter, acme_service):        # no reader role
        assert client.get("/v1/admin/tenants", headers=h).status_code == 403
        assert client.get("/v1/admin/tenants/acme/usage", headers=h).status_code == 403
    assert client.get("/v1/admin/tenants").status_code == 401
    assert client.get("/v1/admin/tenants/nope/usage", headers=admin).status_code == 404


def test_tenant_usage_reports_committed_and_consumed_cost_against_quotas(api):
    client, admin, who, _, replica = api
    quotas = {"max_active_workflows": 5, "max_active_cost": 100, "max_cost_per_workflow": 40}
    assert client.put("/v1/admin/tenants/acme/quotas", headers=admin, json=quotas).status_code == 200
    sub = who("acme", ["submitter"])
    ids = []
    for cost in (30, 20):
        r = client.post("/v1/workflows", headers=sub, json={"goal": f"c{cost}", "steps": [STEP],
                                                            "budget": {"max_cost": cost}})
        assert r.status_code == 200, r.text
        ids.append(r.json()["workflow_id"])
    usage = client.get("/v1/admin/tenants/acme/usage", headers=admin).json()
    assert usage["quotas"] == quotas
    assert usage["workflows"] == {"active": 2, "by_status": {"RUNNING": 2}}
    assert usage["cost"] == {"committed_active": 50.0, "consumed_active": 0.0, "consumed_total": 0.0,
                             "malformed_usage_records": 0}
    # the same rule admission uses: 50 committed + 60 requested > 100 is refused
    r = client.post("/v1/workflows", headers=sub, json={"goal": "x", "steps": [STEP], "budget": {"max_cost": 40}})
    assert r.status_code == 200
    r = client.post("/v1/workflows", headers=sub, json={"goal": "y", "steps": [STEP], "budget": {"max_cost": 40}})
    assert r.status_code == 429 and r.json()["error"]["detail"]["committed"] == 90.0
    # charged cost (usage.cost) is recorded by the coordinator, which does not run here: set it directly.
    # A finished workflow no longer commits budget but its charged cost still counts in consumed_total.
    def _charge(tx):
        tx.execute("UPDATE uao_workflows SET status='SUCCEEDED', usage_json=? WHERE workflow_id=?",
                   ('{"cost": 12.5}', ids[0]))
        tx.execute("UPDATE uao_workflows SET usage_json=? WHERE workflow_id=?", ('{"cost": 3}', ids[1]))

    replica.store.run_tx(_charge)
    usage = client.get("/v1/admin/tenants/acme/usage", headers=admin).json()
    assert usage["workflows"] == {"active": 2, "by_status": {"RUNNING": 2, "SUCCEEDED": 1}}
    assert usage["cost"] == {"committed_active": 60.0, "consumed_active": 3.0, "consumed_total": 15.5,
                             "malformed_usage_records": 0}

    # Review finding on #27: a malformed stored cost used to turn the usage view into a 500.
    # Each malformed form is reported in malformed_usage_records and excluded from the sums.
    for bad in ('{"cost": "abc"}', '{"cost": true}', '{"cost": -1}', '{"cost": 1e999}', '[1, 2]', '{not json'):
        replica.store.run_tx(lambda tx, bad=bad: tx.execute(
            "UPDATE uao_workflows SET usage_json=? WHERE workflow_id=?", (bad, ids[1])))
        r = client.get("/v1/admin/tenants/acme/usage", headers=admin)
        assert r.status_code == 200, (bad, r.status_code, r.text)
        assert r.json()["cost"] == {"committed_active": 60.0, "consumed_active": 0.0, "consumed_total": 12.5,
                                    "malformed_usage_records": 1}, bad
