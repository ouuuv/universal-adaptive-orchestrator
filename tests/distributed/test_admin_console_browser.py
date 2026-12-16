"""Browser smoke test of the admin console on the real API (UAO-P09-101, ADR-0031).

Headless Chromium (Playwright) drives ``/admin`` of a real control-plane process; a real worker process
executes the plans. Each UI action is checked through the API, not only on screen:

* sign-in (bad token rejected), overview;
* create a tenant and set its quotas, then read committed and consumed cost;
* submit a budgeted plan and follow it to SUCCEEDED, with its charged cost;
* decide an approval raised by another principal (scope-bound);
* drain and undrain a node;
* create an entity in the enterprise model, change its state, read its history;
  the entity name is an HTML payload, which must render as text and never run;
* verify the audit chain;
* a tenant viewer sees only its own tenant and nothing of other tenants, and is refused the
  installation-wide cluster view (ADR-0032).

No page errors and no CSP violations are allowed. Without Playwright the test skips, unless
``UAO_REQUIRE_BROWSER=1`` (CI job ``admin-ui-smoke``), where it fails instead.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from harness import Api, wait_until

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - depends on the environment
    sync_playwright = None

XSS = '<img src=x onerror="window.__uao_xss=1">Line & <b>bold</b>'


@pytest.fixture
def browser():
    if sync_playwright is None:
        if os.environ.get("UAO_REQUIRE_BROWSER") == "1":
            pytest.fail("UAO_REQUIRE_BROWSER=1 but playwright is not installed")
        pytest.skip("playwright not installed; runs in CI job admin-ui-smoke")
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # browser binary missing
            if os.environ.get("UAO_REQUIRE_BROWSER") == "1":
                raise
            pytest.skip(f"chromium not available: {exc}")
        yield b
        b.close()


def _shot(page, tmp_path: Path, name: str) -> None:
    path = tmp_path / f"admin-{name}.png"
    page.screenshot(path=str(path), full_page=True)
    out = os.environ.get("UAO_UI_SCREENSHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        shutil.copy(path, Path(out) / path.name)


def _sign_in(page, token: str) -> None:
    page.fill("#token", token)
    page.click("#login-form button[type=submit]")


def test_admin_console_smoke_on_the_real_api(browser, make_cluster, tmp_path):
    c = make_cluster(1)
    url = c.urls[0]
    api = c.api()
    admin_token = c.token_file.read_text().strip()
    c.start_worker("w1", slots=2)
    wait_until(lambda: any(n["name"] == "w1" and n["status"] == "ACTIVE" for n in api.get("/v1/nodes")), 20,
               msg="worker active")

    page = browser.new_page(viewport={"width": 1280, "height": 900})
    problems: list[str] = []
    page.on("pageerror", lambda exc: problems.append(f"pageerror: {exc}"))
    page.on("console", lambda m: problems.append(f"console: {m.text}")
            if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.on("dialog", lambda d: d.accept("smoke"))

    # ------------------------------------------------------------------ sign-in
    page.goto(url + "/admin")
    _sign_in(page, "uaot_not_a_real_token")
    expect(page.get_by_test_id("error").first).to_contain_text("401")
    expect(page.locator("#login")).to_be_visible()
    _sign_in(page, admin_token)
    expect(page.get_by_test_id("whoami")).to_contain_text("admin")
    expect(page.get_by_test_id("replicas")).to_contain_text("true")
    _shot(page, tmp_path, "overview")

    # ------------------------------------------------------------------ tenant, quotas, costs
    page.goto(url + "/admin#tenants")
    page.get_by_test_id("new-tenant-id").fill("acme")
    page.get_by_test_id("new-tenant-name").fill("Acme Manufacturing")
    page.get_by_test_id("create-tenant").click()
    expect(page.get_by_test_id("tenants")).to_contain_text("Acme Manufacturing")
    page.get_by_test_id("tenants").locator("tr", has_text="acme").click()
    quotas = {"max_active_workflows": 10, "max_active_cost": 100, "max_cost_per_workflow": 50}
    page.get_by_test_id("quota-json").fill(json.dumps(quotas))
    page.get_by_test_id("save-quotas").click()
    expect(page.get_by_test_id("notice").last).to_contain_text("Quotas saved")
    assert next(t for t in api.get("/v1/admin/tenants") if t["tenant_id"] == "acme")["quotas"] == quotas
    # invalid quotas are refused by the API and the error is shown
    page.get_by_test_id("quota-json").fill(json.dumps({"max_active_cost": -1}))
    page.get_by_test_id("save-quotas").click()
    expect(page.get_by_test_id("error").last).to_contain_text("400")
    assert next(t for t in api.get("/v1/admin/tenants") if t["tenant_id"] == "acme")["quotas"] == quotas

    # ------------------------------------------------------------------ submit and follow a plan
    page.goto(url + "/admin#workflows")
    plan = {"tenant_id": "acme", "goal": "console smoke plan", "budget": {"max_cost": 20},
            "steps": [{"id": "up", "capability": "uao.builtin.uppercase", "operation": "transform",
                       "input": {"text": "hello"}, "resources": {"cost": 5}}]}
    page.get_by_test_id("wf-json").fill(json.dumps(plan))
    page.get_by_test_id("wf-submit").click()
    expect(page.get_by_test_id("wf-detail")).to_contain_text("console smoke plan")
    wf_id = page.get_by_test_id("notice").last.inner_text().split()[-1]
    api.wait_workflow(wf_id, timeout=40)
    page.get_by_test_id("wf-refresh").click()
    expect(page.get_by_test_id("wf-detail-status")).to_contain_text("SUCCEEDED")
    expect(page.get_by_test_id("workflows").locator("tr", has_text=wf_id)).to_contain_text("SUCCEEDED")
    expect(page.get_by_test_id("wf-usage")).to_contain_text('"cost":5')
    expect(page.get_by_test_id("wf-tasks")).to_contain_text("HELLO")
    _shot(page, tmp_path, "plan")

    page.goto(url + "/admin#tenants")
    page.get_by_test_id("tenants").locator("tr", has_text="acme").click()
    expect(page.get_by_test_id("cost-total")).to_have_text("5")
    expect(page.get_by_test_id("meter-cost")).to_contain_text("0 / 100")
    _shot(page, tmp_path, "tenant-costs")

    # ------------------------------------------------------------------ approval raised by someone else
    sub = api.post("/v1/admin/principals", {"tenant_id": "acme", "name": "s", "roles": ["submitter"]})
    sub_api = Api(c.urls, sub["token"])
    gated = sub_api.post("/v1/workflows", {"goal": "needs approval", "budget": {"max_cost": 10},
                                           "steps": [{"id": "g", "capability": "uao.builtin.uppercase",
                                                      "operation": "transform", "input": {"text": "ok"},
                                                      "requires_approval": True}]})["workflow_id"]
    wait_until(lambda: api.get("/v1/approvals"), 20, msg="approval raised")
    page.goto(url + "/admin#approvals")
    expect(page.get_by_test_id("approval")).to_contain_text(gated)
    page.get_by_test_id("apr-note").fill("checked in console smoke test")
    page.get_by_test_id("apr-approve").click()
    expect(page.get_by_test_id("approval-empty")).to_be_visible()
    api.wait_workflow(gated, timeout=40)
    [apr] = api.get("/v1/approvals?status=APPROVED")
    assert apr["decisions"][0]["note"] == "checked in console smoke test"

    # ------------------------------------------------------------------ node drain / undrain
    node_id = c.node_id("w1")
    page.goto(url + "/admin#nodes")
    page.get_by_test_id("nodes").locator("tr", has_text="w1").click()
    page.get_by_test_id("node-reason").fill("console smoke")
    page.get_by_test_id("node-drain").click()
    wait_until(lambda: next(n for n in api.get("/v1/nodes") if n["node_id"] == node_id)["status"] == "DRAINING", 10,
               msg="node draining")
    expect(page.get_by_test_id("nodes")).to_contain_text("DRAINING")
    page.get_by_test_id("nodes").locator("tr", has_text="w1").click()
    expect(page.get_by_test_id("node-detail")).to_contain_text("drain")
    page.get_by_test_id("node-undrain").click()
    wait_until(lambda: next(n for n in api.get("/v1/nodes") if n["node_id"] == node_id)["status"] == "ACTIVE", 10,
               msg="node active again")
    assert any(e["type"] == "drain" for e in api.get(f"/v1/nodes/{node_id}/history"))

    # ------------------------------------------------------------------ enterprise model
    page.goto(url + "/admin#domain")
    page.get_by_test_id("dom-tenant").fill("acme")
    page.get_by_test_id("dom-reload").click()
    entity = {"type": "Incident", "key": "INC-1", "name": XSS, "attrs": {"severity": "high"}}
    page.get_by_test_id("dom-json").fill(json.dumps(entity))
    page.get_by_test_id("dom-save").click()
    expect(page.get_by_test_id("dom-name")).to_have_text(XSS)          # rendered as text
    page.get_by_test_id("dom-target").select_option("MITIGATED")
    page.get_by_test_id("dom-transition").click()
    expect(page.get_by_test_id("dom-state")).to_have_text("MITIGATED")
    expect(page.get_by_test_id("dom-history").locator("tbody tr")).to_have_count(2)
    expect(page.get_by_test_id("entities")).to_contain_text("Incident:INC-1")
    assert page.evaluate("window.__uao_xss") is None
    assert page.locator("img").count() == 0
    got = api.get("/v1/domain/entities/Incident:INC-1?tenant_id=acme")
    assert got["entity"]["attrs"]["state"] == "MITIGATED" and got["entity"]["name"] == XSS
    _shot(page, tmp_path, "domain")

    # ------------------------------------------------------------------ audit
    page.goto(url + "/admin#audit")
    page.get_by_test_id("audit-verify").click()
    expect(page.get_by_test_id("audit-verify-out")).to_contain_text("true")
    expect(page.get_by_test_id("audit")).to_contain_text("tenant.quotas")
    expect(page.get_by_test_id("audit")).to_contain_text("node.drain")

    # ------------------------------------------------------------------ tenant isolation through the UI
    api.post("/v1/admin/tenants", {"tenant_id": "beta", "name": "Beta"})
    viewer = api.post("/v1/admin/principals", {"tenant_id": "beta", "name": "v", "roles": ["viewer"]})
    page.click("#logout")
    expect(page.locator("#login")).to_be_visible()
    assert page.evaluate("sessionStorage.getItem('uao.admin.token')") is None
    assert page.locator("#status .msg").count() == 0 and page.locator("#view").inner_text() == ""
    page.goto(url + "/admin#tenants")
    _sign_in(page, viewer["token"])
    expect(page.get_by_test_id("tenants")).to_contain_text("Beta")
    expect(page.get_by_test_id("tenants")).not_to_contain_text("acme")
    expect(page.get_by_test_id("cost-total")).to_have_text("0")
    page.goto(url + "/admin#workflows")
    expect(page.get_by_test_id("workflows")).to_have_text("Nothing to show.")
    page.goto(url + "/admin#nodes")
    expect(page.get_by_test_id("nodes")).not_to_contain_text("w1")
    # the installation-wide cluster view is refused to a tenant viewer (P08-004 / ADR-0032)
    page.goto(url + "/admin#overview")
    expect(page.get_by_test_id("cluster-denied")).to_contain_text("403")
    expect(page.get_by_test_id("replicas")).to_have_count(0)
    _shot(page, tmp_path, "viewer")

    assert not problems, problems


def test_a_slow_earlier_view_never_overwrites_the_current_one(browser, make_cluster):
    """Regression: render() is async; a late response for a view the user already left must be dropped.

    Found on PR #35 (CI run 49889515407, admin-ui-smoke [postgresql]): right after an undrain click the
    nodes view was still rendering when the test navigated to #domain, the nodes render finished last and
    replaced the domain view, so ``dom-tenant`` never appeared (Locator.fill timeout). The order is forced
    here by holding the /v1/nodes response until the newer view has rendered.
    """
    from urllib.parse import urlparse

    c = make_cluster(1)
    url = c.urls[0]
    page = browser.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda exc: problems.append(f"pageerror: {exc}"))
    page.goto(url + "/admin")
    _sign_in(page, c.token_file.read_text().strip())
    expect(page.get_by_test_id("whoami")).to_contain_text("admin")

    held = []
    page.route(lambda u: urlparse(u).path == "/v1/nodes", lambda route: held.append(route))
    page.goto(url + "/admin#nodes")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the nodes view never requested /v1/nodes"

    page.goto(url + "/admin#domain")
    expect(page.get_by_test_id("dom-tenant")).to_be_visible()
    expect(page.locator("body")).to_have_attribute("data-ready", "domain")

    page.unroute("**/*")
    for route in held:
        route.continue_()
    page.wait_for_timeout(1500)  # let the stale nodes render finish
    expect(page.get_by_test_id("dom-tenant")).to_be_visible()
    expect(page.locator("#view .view")).to_have_attribute("data-view", "domain")
    expect(page.locator("body")).to_have_attribute("data-ready", "domain")
    assert page.get_by_test_id("nodes").count() == 0

    # the same race across sign-out: a held response must not repaint the previous session's data
    held.clear()
    page.route(lambda u: urlparse(u).path == "/v1/nodes", lambda route: held.append(route))
    page.goto(url + "/admin#nodes")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the nodes view never requested /v1/nodes"
    page.click("#logout")
    expect(page.locator("#login")).to_be_visible()
    page.unroute("**/*")
    for route in held:
        route.continue_()
    page.wait_for_timeout(1500)
    assert page.locator("#view").inner_text() == "" and page.get_by_test_id("nodes").count() == 0
    assert not problems, problems
