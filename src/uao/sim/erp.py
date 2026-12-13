"""ERP REST simulator (procurement, inventory, finance, HR) for enterprise scenarios (ADR-0020).

A small, deterministic stand-in for an ERP's REST API, used by the scenario tests and demos. It is
*not* an ERP. It models the behaviours that matter to an orchestrator:

* bearer-token authentication (token supplied via env/argument, never hard-coded);
* ``Idempotency-Key`` on every mutating call (replays return the original result, a key reused with a
  different body is rejected with 422);
* lookup-by-key endpoints so a worker can reconcile an unknown outcome;
* fault injection (503s, "commit then drop the response") behind a separate admin token.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit


class ErpState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.seq = itertools.count(1)
        self.purchase_orders: dict[str, dict] = {}
        self.receipts: dict[str, dict] = {}
        self.invoices: dict[str, dict] = {}
        self.payments: dict[str, dict] = {}
        self.by_key: dict[str, tuple[str, str, dict]] = {}  # key -> (digest, kind, result)
        self.employees = [
            {"id": "E-100", "name": "Procurement Officer", "department": "procurement"},
            {"id": "E-200", "name": "Finance Controller", "department": "finance"},
            {"id": "E-300", "name": "Warehouse Clerk", "department": "warehouse"},
            {"id": "E-400", "name": "HR Partner", "department": "hr"},
        ]
        self.suppliers = {"SUP-1": {"id": "SUP-1", "name": "Steel Works", "approved": True},
                          "SUP-9": {"id": "SUP-9", "name": "Unvetted Ltd", "approved": False}}
        self.stock: dict[str, float] = {"steel": 100.0, "bearings": 20.0}
        self.faults = {"fail_next": 0, "drop_after_commit": 0}
        self.calls: dict[str, int] = {}

    def new_id(self, prefix: str) -> str:
        return f"{prefix}-{next(self.seq):05d}"


def _digest(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


class _Drop(Exception):
    pass


class _Http(Exception):
    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class ErpHandler(BaseHTTPRequestHandler):
    state: ErpState
    token_sha256: str
    admin_sha256: str

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send(self, status: int, payload: Any) -> None:
        data = json.dumps(payload, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth(self, expected: str) -> None:
        header = self.headers.get("Authorization") or ""
        if not header.lower().startswith("bearer "):
            raise _Http(401, "UNAUTHENTICATED")
        if not hmac.compare_digest(hashlib.sha256(header[7:].strip().encode()).hexdigest(), expected):
            raise _Http(401, "UNAUTHENTICATED")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 256 * 1024:
            raise _Http(413, "TOO_LARGE")
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError as exc:
            raise _Http(400, "BAD_JSON") from exc
        if not isinstance(body, dict):
            raise _Http(400, "BAD_JSON")
        return body

    def _idempotent(self, kind: str, body: dict, apply) -> tuple[int, dict]:
        key = self.headers.get("Idempotency-Key")
        if not key:
            raise _Http(400, "IDEMPOTENCY_KEY_REQUIRED")
        st = self.state
        digest = _digest(body)
        with st.lock:
            if key in st.by_key:
                old_digest, old_kind, result = st.by_key[key]
                if old_digest != digest or old_kind != kind:
                    raise _Http(422, "IDEMPOTENCY_KEY_REUSED", "key reused with a different request")
                return 200, {**result, "replayed": True}
            if st.faults["fail_next"] > 0:
                st.faults["fail_next"] -= 1
                raise _Http(503, "UNAVAILABLE", "injected fault")
            result = apply(body)
            st.by_key[key] = (digest, kind, result)
            drop = st.faults["drop_after_commit"] > 0
            if drop:
                st.faults["drop_after_commit"] -= 1
        if drop:
            raise _Drop()
        return 201, result

    # ------------------------------------------------------------------ business operations
    def _create_po(self, body: dict) -> dict:
        st = self.state
        supplier = st.suppliers.get(body.get("supplier"))
        if supplier is None:
            raise _Http(422, "UNKNOWN_SUPPLIER")
        if not supplier["approved"]:
            raise _Http(409, "SUPPLIER_NOT_APPROVED")
        qty, price = float(body.get("quantity", 0)), float(body.get("unit_price", 0))
        if qty <= 0 or price < 0:
            raise _Http(422, "BAD_QUANTITY")
        po = {"po_id": st.new_id("PO"), "supplier": supplier["id"], "material": body.get("material"),
              "quantity": qty, "unit_price": price, "total": round(qty * price, 2),
              "department": body.get("department"), "status": "OPEN", "received": 0.0, "created_at": time.time()}
        st.purchase_orders[po["po_id"]] = po
        return dict(po)

    def _receive(self, po_id: str, body: dict) -> dict:
        st = self.state
        po = st.purchase_orders.get(po_id)
        if po is None:
            raise _Http(404, "PO_NOT_FOUND")
        qty = float(body.get("quantity", 0))
        if qty <= 0 or po["received"] + qty > po["quantity"]:
            raise _Http(422, "BAD_RECEIPT_QUANTITY")
        po["received"] += qty
        po["status"] = "RECEIVED" if po["received"] >= po["quantity"] else "PARTIALLY_RECEIVED"
        st.stock[po["material"]] = st.stock.get(po["material"], 0.0) + qty
        rec = {"receipt_id": st.new_id("GR"), "po_id": po_id, "quantity": qty, "po_status": po["status"]}
        st.receipts[rec["receipt_id"]] = rec
        return rec

    def _invoice(self, body: dict) -> dict:
        st = self.state
        po = st.purchase_orders.get(body.get("po_id"))
        if po is None:
            raise _Http(404, "PO_NOT_FOUND")
        if po["status"] != "RECEIVED":
            raise _Http(409, "GOODS_NOT_RECEIVED", "three-way match failed: goods not fully received")
        inv = {"invoice_id": st.new_id("INV"), "po_id": po["po_id"], "amount": po["total"], "status": "OPEN"}
        st.invoices[inv["invoice_id"]] = inv
        return inv

    def _pay(self, body: dict) -> dict:
        st = self.state
        inv = st.invoices.get(body.get("invoice_id"))
        if inv is None:
            raise _Http(404, "INVOICE_NOT_FOUND")
        if inv["status"] == "PAID":
            raise _Http(409, "ALREADY_PAID")
        inv["status"] = "PAID"
        pay = {"payment_id": st.new_id("PAY"), "invoice_id": inv["invoice_id"], "amount": inv["amount"]}
        st.payments[pay["payment_id"]] = pay
        return pay

    # ------------------------------------------------------------------ routing
    def _route(self, method: str) -> tuple[int, Any]:
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/")
        st = self.state
        with st.lock:
            st.calls[f"{method} {path.split('/')[3] if path.count('/') >= 3 else path}"] = \
                st.calls.get(f"{method} {path.split('/')[3] if path.count('/') >= 3 else path}", 0) + 1
        if path.startswith("/_sim/"):
            self._auth(self.admin_sha256)
            if method == "POST" and path == "/_sim/faults":
                body = self._body()
                with st.lock:
                    st.faults.update({k: int(v) for k, v in body.items() if k in st.faults})
                    return 200, dict(st.faults)
            if method == "GET" and path == "/_sim/state":
                with st.lock:
                    return 200, {"purchase_orders": list(st.purchase_orders.values()),
                                 "invoices": list(st.invoices.values()), "payments": list(st.payments.values()),
                                 "receipts": list(st.receipts.values()), "stock": dict(st.stock),
                                 "calls": dict(st.calls)}
            raise _Http(404, "NOT_FOUND")
        self._auth(self.token_sha256)
        if method == "GET" and path == "/api/v1/health":
            return 200, {"status": "ok"}
        if method == "GET" and path == "/api/v1/employees":
            dept = parse_qs(parts.query).get("department", [None])[0]
            return 200, {"employees": [e for e in st.employees if dept in (None, e["department"])]}
        if method == "GET" and path == "/api/v1/suppliers":
            return 200, {"suppliers": list(st.suppliers.values())}
        if method == "GET" and path.startswith("/api/v1/stock/"):
            material = unquote(path.rsplit("/", 1)[-1])
            with st.lock:
                return 200, {"material": material, "quantity": st.stock.get(material, 0.0)}
        if method == "GET" and path.startswith("/api/v1/requests/"):
            key = unquote(path.rsplit("/", 1)[-1])
            with st.lock:
                hit = st.by_key.get(key)
            if hit is None:
                raise _Http(404, "NO_SUCH_REQUEST")
            return 200, {**hit[2], "applied": True, "kind": hit[1]}
        if method == "POST" and path == "/api/v1/purchase-orders":
            return self._idempotent("po", self._body(), self._create_po)
        if method == "POST" and path.startswith("/api/v1/purchase-orders/") and path.endswith("/receipts"):
            po_id = path.split("/")[4]
            return self._idempotent("receipt", {"po_id": po_id, **self._body()},
                                    lambda b: self._receive(po_id, b))
        if method == "POST" and path == "/api/v1/invoices":
            return self._idempotent("invoice", self._body(), self._invoice)
        if method == "POST" and path == "/api/v1/payments":
            return self._idempotent("payment", self._body(), self._pay)
        raise _Http(404, "NOT_FOUND")

    def _handle(self, method: str) -> None:
        try:
            status, payload = self._route(method)
            self._send(status, payload)
        except _Drop:
            # the change is committed but the client never sees the answer (unknown outcome)
            self.close_connection = True
            try:
                self.connection.shutdown(2)
            except OSError:
                pass
        except _Http as exc:
            self._send(exc.status, {"error": {"code": exc.code, "message": exc.message}})

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")


def serve_erp(token: str, admin_token: str, host: str = "127.0.0.1", port: int = 0) -> tuple[ThreadingHTTPServer,
                                                                                              ErpState]:
    state = ErpState()
    handler = type("Erp", (ErpHandler,), {"state": state,
                                         "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                                         "admin_sha256": hashlib.sha256(admin_token.encode()).hexdigest()})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="erp-sim", daemon=True).start()
    return server, state


def erp_manifest(capability_id: str, endpoint: str, *, auth_profile: str = "UAO_ERP_TOKEN") -> dict:
    """Capability manifest for the ERP REST API using the generic HTTP connector's routes."""
    def op(name: str, idempotent: bool, reconcile: str | None = None, approval: bool = False) -> dict:
        return {"name": name, "idempotent": idempotent, "input_schema": {"type": "object"},
                "output_schema": {"type": "object"}, "reconcile_operation": reconcile, "requires_approval": approval}

    return {
        "manifest_version": "1.0", "capability_id": capability_id, "name": "ERP (simulated)",
        "description": "Procurement, inventory, finance and HR operations of the ERP REST API.", "kind": "tool",
        "version": "1.0.0", "publisher": "UAO Reference", "source": {"type": "internal",
                                                                    "digest": "sha256:erp-sim-v1"},
        "protocol": "http", "endpoint": endpoint,
        "entrypoint": {"auth_profile": auth_profile, "routes": {
            "create_po": {"method": "POST", "path": "/api/v1/purchase-orders"},
            "receive": {"method": "POST", "path": "/api/v1/purchase-orders/{po_id}/receipts"},
            "invoice": {"method": "POST", "path": "/api/v1/invoices"},
            "pay": {"method": "POST", "path": "/api/v1/payments"},
            "request_status": {"method": "GET", "path": "/api/v1/requests/{idempotency_key}", "not_found": "absent"},
            "employees": {"method": "GET", "path": "/api/v1/employees"},
            "stock": {"method": "GET", "path": "/api/v1/stock/{material}"},
        }},
        "operations": [op("create_po", False, "request_status"), op("receive", False, "request_status"),
                       op("invoice", False, "request_status"), op("pay", False, "request_status", approval=True),
                       op("request_status", True), op("employees", True), op("stock", True)],
        "permissions": {"filesystem": [], "network": "allowlist", "secrets": [auth_profile]},
        "resource_limits": {"cpu": "1", "memory_mb": 128}, "risk_class": "medium", "license": "Apache-2.0",
        "owner": "uao-core", "provenance": {"source_digest": "sha256:erp-sim-v1", "builder": "uao-reference"},
        "tags": ["erp", "simulator", "enterprise"],
    }


def main_erp(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="uao erp-sim", description="ERP REST simulator (test/demo only)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8300)
    args = parser.parse_args(argv)
    token, admin = os.environ.get("UAO_ERP_SIM_TOKEN"), os.environ.get("UAO_ERP_SIM_ADMIN_TOKEN")
    if not token or not admin:
        print("set UAO_ERP_SIM_TOKEN and UAO_ERP_SIM_ADMIN_TOKEN")
        return 2
    server, _ = serve_erp(token, admin, args.host, args.port)
    print(json.dumps({"listening": f"http://{args.host}:{server.server_address[1]}"}))
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()
    return 0
