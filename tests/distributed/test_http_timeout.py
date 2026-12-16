"""HTTP connector timeouts (UAO-P04-103 acceptance: "real HTTP integration test with timeout, auth and failure").

CR-0006 (E6) found that the timeout part of the criterion had no direct test. These tests close that evidence gap:

* connector level: a real HTTP server that answers too late makes ``HttpConnector.invoke`` raise a retryable
  ``TIMEOUT`` within the context deadline, not after the server's delay; the request did reach the server, so a
  timeout is never treated as "definitely not applied" by the worker (the effect ledger goes to reconcile);
* distributed path: a step's ``timeout_seconds`` travels control plane -> dispatch -> worker process ->
  connector; the first attempt times out against the slow server and the retry succeeds (SQLite and PostgreSQL).
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from uao.config import Settings
from uao.connectors import ConnectorRegistry
from uao.connectors.base import InvocationContext
from uao.distributed.worker import DEFINITELY_NOT_APPLIED
from uao.errors import ErrorCategory, TimeoutError_
from uao.models import CapabilityManifest

TOKEN = "slow-api-token"
SLOW_SECONDS = 3.0


class _Slow:
    """A real HTTP server: the first ``slow_calls`` requests are answered after ``SLOW_SECONDS``."""

    def __init__(self, slow_calls: int) -> None:
        self.slow_calls = slow_calls
        self.hits: list[dict] = []
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                with outer.lock:
                    n = len(outer.hits)
                    outer.hits.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                       "at": time.time()})
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    self.send_response(401)
                    self.end_headers()
                    return
                if n < outer.slow_calls:
                    time.sleep(SLOW_SECONDS)
                body = json.dumps({"item": self.path.rsplit("/", 1)[-1], "call": n + 1}).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client gave up (timeout): expected for the slow calls

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _manifest(capability_id: str, endpoint: str) -> dict:
    return {
        "manifest_version": "1.0", "capability_id": capability_id, "name": "Slow REST API (test)",
        "description": "REST lookup that answers after a delay.", "kind": "tool", "version": "1.0.0",
        "publisher": "UAO Tests", "source": {"type": "internal", "digest": "sha256:slow-api-test"},
        "protocol": "http", "endpoint": endpoint,
        "entrypoint": {"auth_profile": "UAO_SLOW_API_TOKEN",
                       "routes": {"lookup": {"method": "GET", "path": "/api/v1/items/{item}"}}},
        "operations": [{"name": "lookup", "idempotent": True, "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"}}],
        "permissions": {"filesystem": [], "network": "allowlist", "secrets": ["UAO_SLOW_API_TOKEN"]},
        "resource_limits": {"cpu": "1", "memory_mb": 64}, "risk_class": "low", "license": "Apache-2.0",
        "owner": "uao-tests", "provenance": {"source_digest": "sha256:slow-api-test", "builder": "uao-tests"},
        "tags": ["test"],
    }


@pytest.fixture
def slow():
    srv = _Slow(slow_calls=1)
    yield srv
    srv.close()


def test_http_connector_times_out_within_the_context_deadline(slow, monkeypatch):
    monkeypatch.setenv("UAO_SLOW_API_TOKEN", TOKEN)
    conn = ConnectorRegistry(Settings.from_env()).create(
        CapabilityManifest.model_validate(_manifest("t.slow", slow.url)))
    ctx = InvocationContext(task_id="t", workflow_id="wf", trace_id="0" * 32, idempotency_key="k-timeout",
                            timeout_seconds=1)
    started = time.monotonic()
    with pytest.raises(TimeoutError_) as exc:
        conn.invoke("lookup", {"item": "A-1"}, ctx)
    elapsed = time.monotonic() - started
    assert exc.value.category == ErrorCategory.TIMEOUT and exc.value.retryable is True
    assert "timed out after 1s" in str(exc.value)
    assert 0.9 <= elapsed < SLOW_SECONDS - 0.5, elapsed  # bounded by the deadline, not by the server
    # the request reached the server with the resolved credential: the effect may have happened, so a timeout
    # must never be classified as "definitely not applied" (the worker then routes it to reconcile)
    assert len(slow.hits) == 1 and slow.hits[0]["auth"] == f"Bearer {TOKEN}"
    assert ErrorCategory.TIMEOUT not in DEFINITELY_NOT_APPLIED
    # the next call is answered in time
    out = conn.invoke("lookup", {"item": "A-1"}, ctx).output
    assert out == {"item": "A-1", "call": 2}


def test_step_timeout_reaches_the_worker_connector_and_the_retry_succeeds(make_cluster, slow):
    port = int(slow.url.rsplit(":", 1)[1])
    cluster = make_cluster(1, env={"UAO_EGRESS_ALLOWLIST": f"127.0.0.1:{port}", "UAO_SLOW_API_TOKEN": TOKEN})
    api = cluster.api()
    api.post("/v1/admin/tenants", {"tenant_id": "acme", "name": "Acme"})
    cluster.start_worker("w1", slots=2)
    manifest = _manifest("acme.slow", slow.url)
    api.post("/v1/capabilities", {"manifest": manifest, "tenant_id": "acme"})
    for target in ("quarantined", "inspected", "tested", "approved", "active"):
        api.post(f"/v1/capabilities/{manifest['capability_id']}/transition", {"target": target})
    wf_id = api.post("/v1/workflows", {"goal": "lookup with timeout", "tenant_id": "acme", "steps": [
        {"id": "lookup", "capability": "acme.slow", "operation": "lookup", "input": {"item": "A-7"},
         "timeout_seconds": 1, "max_attempts": 2}]})["workflow_id"]
    wf = api.wait_workflow(wf_id, statuses=("SUCCEEDED", "FAILED"), timeout=60)
    assert wf["status"] == "SUCCEEDED", wf
    task = next(t for t in wf["tasks"] if t["step_id"] == "lookup")
    assert task["output"] == {"item": "A-7", "call": 2}
    # exactly two HTTP calls: the first was abandoned by the worker after ~1 s (the server would have answered
    # after 3 s), the second answered in time
    assert len(slow.hits) == 2, slow.hits
    gap = slow.hits[1]["at"] - slow.hits[0]["at"]
    assert gap < SLOW_SECONDS, gap
    text = json.dumps(api.get(f"/v1/workflows/{wf_id}/events"))
    assert "TIMEOUT" in text, text[:2000]
