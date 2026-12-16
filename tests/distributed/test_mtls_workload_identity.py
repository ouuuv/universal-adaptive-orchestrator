"""UAO-P08-101 / ADR-0030: node workload identity over mutual TLS.

These are real TLS connections to a real control-plane process. The PKI is generated per test: a node CA,
a server certificate, two node certificates from that CA, and one certificate from a foreign CA. The tests
check that a stolen node token cannot be used on a connection with a different certificate, with no
certificate, or with a certificate the node CA did not sign.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
from pathlib import Path

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from uao.security import workload_identity as wi

from harness import Proc, _env, free_port, wait_until


# --------------------------------------------------------------------------- PKI
def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _write(path: Path, cert: x509.Certificate, key) -> tuple[str, str]:
    path.with_suffix(".crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    path.with_suffix(".key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                           serialization.PrivateFormat.PKCS8,
                                                           serialization.NoEncryption()))
    return str(path.with_suffix(".crt")), str(path.with_suffix(".key"))


class _CA:
    def __init__(self, cn: str) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.timezone.utc)
        self.cert = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(_name(cn))
                     .public_key(self.key.public_key()).serial_number(x509.random_serial_number())
                     .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
                     .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                     .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.key.public_key()),
                                    critical=False)
                     .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                                  content_commitment=False, key_encipherment=False,
                                                  data_encipherment=False, key_agreement=False,
                                                  encipher_only=False, decipher_only=False), critical=True)
                     .sign(self.key, hashes.SHA256()))

    def issue(self, cn: str, *, server: bool) -> tuple[x509.Certificate, object]:
        key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.timezone.utc)
        b = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(self.cert.subject)
             .public_key(key.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
             .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
             # RFC 5280 key identifiers: Python 3.13+ verifies with VERIFY_X509_STRICT and needs them
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                            critical=False)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
             .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH if server
                                                   else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False))
        if server:
            b = b.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                                critical=False)
        return b.sign(self.key, hashes.SHA256()), key


@pytest.fixture()
def pki(tmp_path):
    ca, foreign = _CA("uao-node-ca"), _CA("someone-else")
    d = tmp_path / "pki"
    d.mkdir()
    (d / "ca.crt").write_bytes(ca.cert.public_bytes(serialization.Encoding.PEM))
    out = {"ca": str(d / "ca.crt"), "server": _write(d / "server", *ca.issue("127.0.0.1", server=True))}
    for name, issuer in (("node_a", ca), ("node_b", ca), ("rogue", foreign)):
        cert, key = issuer.issue(name, server=False)
        out[name] = _write(d / name, cert, key)
        out[name + "_fp"] = wi.cert_fingerprint(cert.public_bytes(serialization.Encoding.DER))

    def issue_for(cn: str, *, issuer=ca) -> tuple[str, str]:
        cert, key = issuer.issue(cn, server=False)
        return _write(d / ("issued-" + cn.replace(":", "_")), cert, key)

    out["issue_for"] = issue_for
    return out


@pytest.fixture()
def tls_server(store_url, tmp_path, pki):
    procs: list[Proc] = []

    def start(**env: str) -> tuple[str, str]:
        port = free_port()
        token_file = tmp_path / f"admin-{port}.tok"
        proc = Proc(["server", "--store", store_url, "--port", str(port), "--replica-id", f"tls{port}",
                     "--ssl-certfile", pki["server"][0], "--ssl-keyfile", pki["server"][1],
                     "--ssl-client-ca", pki["ca"]],
                    tmp_path / f"tls{port}.log", _env({"UAO_BOOTSTRAP_TOKEN_FILE": str(token_file), **env})).start()
        procs.append(proc)
        url = f"https://127.0.0.1:{port}"
        wait_until(lambda: requests.get(url + "/v1/health", verify=pki["ca"], timeout=1).ok, 30, msg="tls up")
        wait_until(lambda: token_file.exists() and token_file.read_text(), 10, msg="bootstrap token")
        return url, token_file.read_text().strip()

    yield start
    for p in procs:
        p.stop()


def _call(pki, url, method, path, *, token=None, cert=None, body=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return requests.request(method, url + path, json=body, headers=headers, verify=pki["ca"], cert=cert, timeout=10)


def _enroll(pki, url, admin) -> str:
    r = _call(pki, url, "POST", "/v1/admin/enrollment-tokens", token=admin, body={"pool": "default", "site": "*"})
    assert r.status_code == 200, r.text
    return r.json()["enrollment_token"]


def _register(pki, url, enrollment, cert):
    return _call(pki, url, "POST", "/v1/nodes/register", cert=cert,
                 body={"enrollment_token": enrollment, "info": {"name": "n", "slots": 1}})


def _heartbeat(pki, url, node, cert):
    return _call(pki, url, "POST", f"/v1/nodes/{node['node_id']}/heartbeat", token=node["token"], cert=cert,
                 body={"leases": []})


def _audit(pki, url, admin) -> list[dict]:
    rows, after = [], 0
    while batch := _call(pki, url, "GET", f"/v1/audit?after={after}", token=admin).json():
        rows += batch
        after = batch[-1]["seq"]
    return rows


# --------------------------------------------------------------------------- tests
def test_node_token_is_bound_to_the_enrolment_certificate(tls_server, pki):
    url, admin = tls_server()
    node = _register(pki, url, _enroll(pki, url, admin), pki["node_a"]).json()
    assert node["token"]

    assert _heartbeat(pki, url, node, pki["node_a"]).status_code == 200
    # the same token from another CA-signed node certificate, or without a certificate, is refused
    other = _heartbeat(pki, url, node, pki["node_b"])
    assert other.status_code == 403 and other.json()["error"]["detail"]["reason"] == "client_certificate_mismatch"
    bare = _heartbeat(pki, url, node, None)
    assert bare.status_code == 403 and bare.json()["error"]["detail"]["reason"] == "client_certificate_required"
    # a certificate from a foreign CA never gets past TLS. With TLS 1.3 the server's alert arrives after the
    # client finished its side of the handshake, so it surfaces as SSLError or as a dropped connection;
    # either way no HTTP response is produced (SSLError is a ConnectionError subclass).
    with pytest.raises(requests.exceptions.ConnectionError):
        _heartbeat(pki, url, node, pki["rogue"])
    # re-registration cannot move the binding to another certificate
    rebind = _call(pki, url, "POST", "/v1/nodes/register", token=node["token"], cert=pki["node_b"],
                   body={"info": {"name": "n"}})
    assert rebind.status_code == 403

    rows = _audit(pki, url, admin)
    reg = next(r for r in rows if r["action"] == "node.register" and r["resource_id"] == node["node_id"])
    assert json.loads(reg["detail_json"])["cert_sha256"] == pki["node_a_fp"]
    denials = [json.loads(r["detail_json"])["reason"] for r in rows if r["action"] == "auth.context_denied"]
    assert "client_certificate_mismatch" in denials and "client_certificate_required" in denials
    assert _call(pki, url, "GET", "/v1/audit/verify", token=admin).json()["ok"] is True


def test_human_tokens_work_over_tls_without_a_client_certificate(tls_server, pki):
    url, admin = tls_server()
    assert _call(pki, url, "GET", "/v1/nodes", token=admin).status_code == 200


def test_required_client_certificates_refuse_unbound_node_enrolment(tls_server, pki):
    url, admin = tls_server(UAO_NODE_REQUIRE_CLIENT_CERT="1")
    refused = _register(pki, url, _enroll(pki, url, admin), None)
    assert refused.status_code == 401
    node = _register(pki, url, _enroll(pki, url, admin), pki["node_b"]).json()
    assert _heartbeat(pki, url, node, pki["node_b"]).status_code == 200


def test_unbound_legacy_node_is_bound_only_to_a_certificate_naming_it(tls_server, pki):
    url, admin = tls_server()
    node = _register(pki, url, _enroll(pki, url, admin), None).json()   # TLS without a client cert
    assert _heartbeat(pki, url, node, None).status_code == 200            # unbound: token alone still works

    # Review finding on #26: a stolen unbound token plus *any* certificate from the node CA used to bind
    # the credential to the thief's certificate and lock the real node out. Now refused.
    hijack = _call(pki, url, "POST", "/v1/nodes/register", token=node["token"], cert=pki["node_a"],
                   body={"info": {"name": "n"}})
    assert hijack.status_code == 403, hijack.text
    assert hijack.json()["error"]["detail"]["reason"] == "certificate_does_not_name_node"
    assert _heartbeat(pki, url, node, None).status_code == 200            # still unbound, real node not locked out
    assert _heartbeat(pki, url, node, pki["node_a"]).status_code == 200

    # a certificate whose CN is the node_id binds the credential
    own = pki["issue_for"](node["node_id"])
    again = _call(pki, url, "POST", "/v1/nodes/register", token=node["token"], cert=own,
                  body={"info": {"name": "n"}})
    assert again.status_code == 200, again.text
    assert _heartbeat(pki, url, node, None).status_code == 403            # now bound
    assert _heartbeat(pki, url, node, pki["node_a"]).status_code == 403
    assert _heartbeat(pki, url, node, own).status_code == 200
    rows = _audit(pki, url, admin)
    refused = [r for r in rows if r["action"] == "node.certificate_bind_refused"]
    assert len(refused) == 1 and refused[0]["resource_id"] == node["node_id"]
    assert json.loads(refused[0]["detail_json"])["cert_sha256"] == pki["node_a_fp"]
    assert any(r["action"] == "node.certificate_bound" and r["resource_id"] == node["node_id"] for r in rows)
    assert _call(pki, url, "GET", "/v1/audit/verify", token=admin).json()["ok"] is True


def test_cert_names_from_parsed_peer_certificate():
    parsed = {"subject": ((("countryName", "SA"),), (("commonName", "node_abc"),)),
              "subjectAltName": (("DNS", "n1.example"), ("URI", "uao://node/x"), ("IP Address", "10.0.0.1"))}
    names = wi.cert_names(parsed)
    assert names == ("node_abc", "n1.example", "uao://node/x")
    assert wi.names_node(names, "node_abc") and not wi.names_node(names, "node_ab") and not wi.names_node((), "")
    assert wi.cert_names(None) == () and wi.cert_names({}) == ()


def test_worker_process_runs_a_workflow_over_mtls(tls_server, pki, tmp_path):
    url, admin = tls_server(UAO_NODE_REQUIRE_CLIENT_CERT="1")
    assert _call(pki, url, "POST", "/v1/admin/tenants", token=admin,
                 body={"tenant_id": "acme", "name": "Acme"}).status_code in (200, 201)
    tok = tmp_path / "enroll.tok"
    tok.write_text(_enroll(pki, url, admin))
    cred = tmp_path / "w.cred.json"
    worker = Proc(["worker", "--server", url, "--credential-file", str(cred), "--enrollment-token-file", str(tok),
                   "--name", "w", "--slots", "1", "--spool", str(tmp_path / "w.spool.db"), "--ca-bundle", pki["ca"],
                   "--client-cert", pki["node_a"][0], "--client-key", pki["node_a"][1]],
                  tmp_path / "w.log", _env()).start()
    try:
        wait_until(lambda: cred.exists(), 20, msg="worker enrolled over mTLS")
        r = _call(pki, url, "POST", "/v1/workflows", token=admin,
                  body={"goal": "g", "tenant_id": "acme", "steps": [
                      {"id": "a", "capability": "uao.builtin.uppercase", "operation": "transform",
                       "input": {"text": "mtls"}}]})
        assert r.status_code in (200, 201, 202), r.text
        wf_id = r.json()["workflow_id"]
        wf = wait_until(lambda: (w := _call(pki, url, "GET", f"/v1/workflows/{wf_id}", token=admin).json())
                        ["status"] in ("SUCCEEDED", "FAILED") and w, 40, msg="workflow done")
        assert wf["status"] == "SUCCEEDED"
    finally:
        worker.stop()


# --------------------------------------------------------------------------- pure units
def test_binding_decisions():
    fp = "sha256:" + "a" * 64
    other = "sha256:" + "b" * 64
    assert wi.check_binding({}, "user", None, require_for_nodes=True).allow
    assert wi.check_binding({}, "node", None, require_for_nodes=False).allow
    assert wi.check_binding({}, "node", None, require_for_nodes=True).reason == "client_certificate_required"
    assert wi.check_binding({"cert_sha256": fp}, "node", fp, require_for_nodes=False).allow
    assert wi.check_binding({"cert_sha256": fp}, "node", other, require_for_nodes=False).reason \
        == "client_certificate_mismatch"
    assert wi.check_binding({"cert_sha256": fp}, "user", None, require_for_nodes=False).reason \
        == "client_certificate_required"
    for bad in ("", "sha256:xyz", 5, "md5:" + "a" * 32):
        assert wi.check_binding({"cert_sha256": bad}, "node", fp, require_for_nodes=False).reason \
            == "invalid_certificate_binding"


@pytest.mark.parametrize("injected", ["sha256:" + "c" * 64, None])
def test_connection_fingerprint_overrides_anything_already_in_the_scope(injected):
    import asyncio

    seen = {}

    async def app(scope, receive, send):
        seen["fp"] = wi.peer_fingerprint(scope)

    spoof = {"type": "http", "extensions": {wi.SCOPE_KEY: {"client_cert_sha256": "sha256:" + "f" * 64}}}
    asyncio.run(wi._wrap_app(app, injected)(spoof, None, None))
    assert seen["fp"] == injected
    assert wi.peer_fingerprint({"extensions": {wi.SCOPE_KEY: {"client_cert_sha256": "not-a-fp"}}}) is None
