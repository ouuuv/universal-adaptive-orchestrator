"""SSRF guard for outbound calls made by effect connectors and outbox webhooks."""

from __future__ import annotations

import socket

import pytest

from uao.security.egress import EgressDenied, check_egress


def fake_resolver(mapping):
    def _resolve(host, port, proto=0):
        if host not in mapping:
            raise socket.gaierror("unknown")
        return [(socket.AF_INET, socket.SOCK_STREAM, proto, "", (a, port)) for a in mapping[host]]

    return _resolve


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://localhost:8080/", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://[fd00::1]/", "http://0.0.0.0/",
    "http://[::ffff:127.0.0.1]/",
])
def test_internal_addresses_blocked(url):
    with pytest.raises(EgressDenied):
        check_egress(url, allowlist=set())


@pytest.mark.parametrize("url", ["file:///etc/passwd", "gopher://x/", "ftp://example.com/", "http://user:pw@example.com/"])
def test_bad_schemes_and_credentials_blocked(url):
    with pytest.raises(EgressDenied):
        check_egress(url, allowlist=set(), resolver=fake_resolver({"example.com": ["93.184.215.14"]}))


def test_hostname_resolving_to_private_address_blocked():
    resolver = fake_resolver({"evil.example": ["93.184.215.14", "10.1.2.3"]})
    with pytest.raises(EgressDenied, match="non-public"):
        check_egress("https://evil.example/", allowlist=set(), resolver=resolver)


def test_public_and_allowlisted_allowed():
    resolver = fake_resolver({"api.example": ["93.184.215.14"]})
    assert check_egress("https://api.example/v1", allowlist=set(), resolver=resolver)
    assert check_egress("http://127.0.0.1:9000/effects", allowlist={"127.0.0.1:9000"})
    with pytest.raises(EgressDenied):
        check_egress("http://127.0.0.1:9001/effects", allowlist={"127.0.0.1:9000"})


def test_effect_connector_does_not_follow_redirects(tmp_path, monkeypatch):
    """A 30x from an approved endpoint must not be followed to an internal target."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    hits = []

    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(307)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    monkeypatch.setenv("UAO_EGRESS_ALLOWLIST", f"127.0.0.1:{port}")
    from uao.config import Settings
    from uao.connectors import ConnectorRegistry, InvocationContext
    from uao.distributed.builtin_manifests import effect_manifest
    from uao.errors import UAOError
    from uao.models import CapabilityManifest

    conn = ConnectorRegistry(Settings()).create(
        CapabilityManifest.model_validate(effect_manifest("t.eff", f"http://127.0.0.1:{port}")))
    ctx = InvocationContext(task_id="t", workflow_id="w", trace_id="x", tenant_id="acme", idempotency_key="k1")
    try:
        with pytest.raises(UAOError):
            conn.invoke("post", {}, ctx)
    finally:
        srv.shutdown()
    assert hits == ["/effects"]
