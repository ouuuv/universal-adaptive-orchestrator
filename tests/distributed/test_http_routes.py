"""Generic HTTP connector: REST routes, Idempotency-Key, redirects, egress guard (ADR-0020)."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from uao.config import Settings
from uao.connectors import ConnectorRegistry
from uao.connectors.base import InvocationContext
from uao.errors import UAOError
from uao.models import CapabilityManifest
from uao.sim.erp import erp_manifest, serve_erp

TOKEN, ADMIN = "erp-unit-token", "erp-unit-admin"


@pytest.fixture
def erp(monkeypatch):
    server, state = serve_erp(TOKEN, ADMIN)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("UAO_ERP_TOKEN", TOKEN)
    yield url, state
    server.shutdown()


def conn(url):
    return ConnectorRegistry(Settings.from_env()).create(CapabilityManifest.model_validate(erp_manifest("t.erp", url)))


def ctx(key="acme:wf_1:po"):
    return InvocationContext(task_id="t", workflow_id="wf_1", trace_id="0" * 32, idempotency_key=key)


PO = {"supplier": "SUP-1", "material": "steel", "quantity": 2, "unit_price": 10}


def test_routes_idempotency_and_reconcile_lookup(erp):
    url, state = erp
    c = conn(url)
    out = c.invoke("create_po", PO, ctx()).output
    assert out["po_id"].startswith("PO-") and out["total"] == 20
    again = c.invoke("create_po", PO, ctx()).output
    assert again["po_id"] == out["po_id"] and again["replayed"] is True and len(state.purchase_orders) == 1
    with pytest.raises(UAOError):  # same key, different body -> 422 from the ERP
        c.invoke("create_po", {**PO, "quantity": 3}, ctx())
    status = c.invoke("request_status", {}, ctx()).output
    assert status["applied"] is True and status["po_id"] == out["po_id"]
    assert c.invoke("request_status", {}, ctx("acme:wf_1:never")).output == {"applied": False}
    stock = c.invoke("stock", {"material": "steel"}, ctx("k2")).output
    assert stock["quantity"] == 100.0


def test_business_errors_are_not_retryable(erp):
    url, _state = erp
    c = conn(url)
    with pytest.raises(UAOError) as exc:
        c.invoke("create_po", {**PO, "supplier": "SUP-9"}, ctx("k-unvetted"))
    assert "SUPPLIER_NOT_APPROVED" in str(exc.value.detail)
    with pytest.raises(UAOError):
        c.invoke("receive", {"po_id": None}, ctx("k-missing"))  # missing path parameter


def test_auth_required(erp, monkeypatch):
    url, _ = erp
    monkeypatch.setenv("UAO_ERP_TOKEN", "wrong")
    with pytest.raises(UAOError):
        conn(url).invoke("employees", {}, ctx("k3"))


def test_redirects_are_not_followed_and_egress_enforced(monkeypatch):
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setenv("UAO_ERP_TOKEN", TOKEN)
    try:
        with pytest.raises(UAOError) as exc:
            conn(url).invoke("employees", {}, ctx("k4"))
        assert "redirect" in str(exc.value) and hits == ["/api/v1/employees"]
        monkeypatch.setenv("UAO_EGRESS_ENFORCE", "1")
        monkeypatch.delenv("UAO_EGRESS_ALLOWLIST", raising=False)
        with pytest.raises(Exception) as exc:
            conn(url).invoke("employees", {}, ctx("k5"))
        assert "non-public" in str(exc.value) and hits == ["/api/v1/employees"]
        monkeypatch.setenv("UAO_EGRESS_ALLOWLIST", f"127.0.0.1:{srv.server_address[1]}")
        with pytest.raises(UAOError):
            conn(url).invoke("employees", {}, ctx("k6"))  # allowed -> reaches the server -> 302 refused
        assert len(hits) == 2
    finally:
        srv.shutdown()


def test_erp_fault_injection_needs_admin_token(erp):
    url, _ = erp
    r = requests.post(url + "/_sim/faults", json={"fail_next": 1}, headers={"Authorization": f"Bearer {TOKEN}"},
                      timeout=5)
    assert r.status_code == 401
