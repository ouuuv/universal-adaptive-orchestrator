"""Connector tests: builtin, process, MCP, HTTP and human."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from uao.connectors import InvocationContext
from uao.models import CapabilityManifest

ROOT = Path(__file__).resolve().parents[1]


def _ctx(**overrides):
    data = {
        "task_id": "task_test",
        "workflow_id": "wf_test",
        "trace_id": "trace_test",
        "timeout_seconds": 10,
    }
    data.update(overrides)
    return InvocationContext(**data)


def test_builtin_normalizer(uao):
    record = uao.registry.get("uao.builtin.text-normalizer")
    connector = uao.connectors.create(record.manifest)
    envelope = connector.invoke("normalize", {"text": "  a   b  ", "lowercase": True}, _ctx())
    assert envelope.status == "succeeded"
    assert envelope.output["normalized_text"] == "a b"


def test_builtin_unsupported_operation(uao):
    record = uao.registry.get("uao.builtin.text-normalizer")
    connector = uao.connectors.create(record.manifest)
    with pytest.raises(Exception):
        connector.invoke("missing", {}, _ctx())


def test_process_connector(uao):
    manifest = CapabilityManifest.model_validate(
        {
            "manifest_version": "1.0",
            "capability_id": "org.test.process",
            "name": "Process",
            "description": "Process test.",
            "kind": "tool",
            "version": "1.0.0",
            "publisher": "Tests",
            "source": {"type": "file", "digest": "sha256:p"},
            "protocol": "process-json-stdio",
            "entrypoint": {"command": [sys.executable, str(ROOT / "examples/tools/echo_tool.py")]},
            "operations": [{"name": "echo", "input_schema": {}, "output_schema": {}}],
            "permissions": {},
            "resource_limits": {},
            "risk_class": "low",
            "owner": "tests",
        }
    )
    connector = uao.connectors.create(manifest)
    envelope = connector.invoke("echo", {"a": 1}, _ctx())
    assert envelope.output == {"echo": {"a": 1}}


def test_mcp_connector(uao):
    manifest = CapabilityManifest.model_validate(
        {
            "manifest_version": "1.0",
            "capability_id": "org.test.mcp",
            "name": "MCP",
            "description": "MCP test.",
            "kind": "tool",
            "version": "1.0.0",
            "publisher": "Tests",
            "source": {"type": "file", "digest": "sha256:m"},
            "protocol": "mcp",
            "entrypoint": {"command": [sys.executable, str(ROOT / "examples/tools/mcp_server.py")]},
            "operations": [{"name": "echo", "input_schema": {}, "output_schema": {}}],
            "permissions": {},
            "resource_limits": {},
            "risk_class": "low",
            "owner": "tests",
        }
    )
    connector = uao.connectors.create(manifest)
    assert connector.health() == "healthy"
    envelope = connector.invoke("echo", {"b": 2}, _ctx())
    assert envelope.output == {"echo": {"b": 2}}


class _EchoHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        payload = json.dumps({"output": {"echo": body.get("input", {})}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):  # silence
        return


@pytest.fixture()
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_http_connector(uao, http_server):
    manifest = CapabilityManifest.model_validate(
        {
            "manifest_version": "1.0",
            "capability_id": "org.test.http",
            "name": "HTTP",
            "description": "HTTP test.",
            "kind": "api",
            "version": "1.0.0",
            "publisher": "Tests",
            "source": {"type": "url", "digest": "sha256:h"},
            "protocol": "http",
            "endpoint": http_server,
            "entrypoint": {"method": "POST", "path": "/invoke"},
            "operations": [{"name": "echo", "input_schema": {}, "output_schema": {}}],
            "permissions": {},
            "resource_limits": {},
            "risk_class": "low",
            "owner": "tests",
        }
    )
    connector = uao.connectors.create(manifest)
    envelope = connector.invoke("echo", {"c": 3}, _ctx())
    assert envelope.output == {"echo": {"c": 3}}


def test_human_connector_requests_approval(uao):
    record = uao.registry.get("uao.builtin.human-review")
    connector = uao.connectors.create(record.manifest)
    envelope = connector.invoke("review", {"prompt": "ok?"}, _ctx())
    assert envelope.status == "needs_approval"
    assert envelope.output["prompt"] == "ok?"
