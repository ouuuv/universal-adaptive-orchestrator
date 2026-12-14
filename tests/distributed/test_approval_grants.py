"""Signed approval grants (ADR-0027): the control plane signs, the OT gateway verifies independently.

Regression: before ADR-0027 the gateway accepted any non-empty ``approval_ref`` string, so a caller holding the
gateway write token could invent an approval. Simulator backend only; SQLite and PostgreSQL for the
control-plane part (store_url fixture).
"""

from __future__ import annotations

import dataclasses
import os
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from inproc import FAST, Env
from uao.ot.gateway import Denied, Gateway, serve, sha256_hex
from uao.ot.plant import Plant
from uao.security.approval_grant import (GrantError, GrantSigner, GrantVerifier, _b64d, _b64e, canonical,
                                         check_binding, generate_key_file)

WRITER = "writer-token-test-only"
SIGNER = GrantSigner(Ed25519PrivateKey.generate())
TAG = "L1.M1.speed_setpoint"


def mint(value=800, rid="r1", approval="apv_1", *, tag=TAG, site="plant-1", operation="write_setpoint", ttl=300.0,
         now=None, signer=SIGNER):
    return signer.issue({"approval_id": approval, "tenant_id": "acme", "workflow_id": "wf", "task_id": "t",
                         "capability_id": "acme.ot", "operation": operation, "site": site, "request_id": rid,
                         "input": {"tag": tag, "value": value}}, ttl=ttl, now=now)


def gateway(tmp_path, **over):
    cfg = {"gateway_id": "gw", "site": "plant-1", "mode": "advisory-write",
           "clients": [{"name": "w", "token_sha256": sha256_hex(WRITER), "scopes": ["read", "write"]}],
           "read_allowlist": ["L1.*"], "write_allowlist": [{"tag": TAG, "min": 100, "max": 1200, "max_step": 300}],
           "min_write_interval_seconds": 1, "approval_public_keys": {SIGNER.kid: SIGNER.public_key},
           "audit_path": str(tmp_path / "audit.jsonl"), **over}
    plant = Plant({"L1": ["M1"]})
    return Gateway(cfg, plant), plant


def do_write(gw, value=800, rid="r1", **body):
    client = gw.authenticate(f"Bearer {WRITER}")
    return gw.write(client, {"tag": TAG, "value": value, "request_id": rid, **body})


def code_of(fn):
    with pytest.raises(Denied) as exc:
        fn()
    return exc.value.code


# ---------------------------------------------------------------------------- token verification
def test_verifier_accepts_a_valid_grant_and_rejects_tampering():
    v = GrantVerifier({SIGNER.kid: SIGNER.public_key})
    tok = mint()
    claims = v.verify(tok)
    assert claims["approval_id"] == "apv_1" and claims["kid"] == SIGNER.kid
    prefix, payload, sig = tok.split(".")
    forged = dict(claims, input={"tag": TAG, "value": 1200})
    for bad in (f"{prefix}.{_b64e(canonical(forged))}.{sig}",                    # payload changed
                f"{prefix}.{payload}.{_b64e(b'x' * 64)}",                        # signature changed
                f"uaoag0.{payload}.{sig}", "garbage", tok + ".x"):
        with pytest.raises(GrantError) as exc:
            v.verify(bad)
        assert exc.value.code == "APPROVAL_INVALID"
    with pytest.raises(GrantError) as exc:
        v.verify(None)
    assert exc.value.code == "APPROVAL_REQUIRED"
    other = GrantSigner(Ed25519PrivateKey.generate())                           # signed by an unknown key
    with pytest.raises(GrantError):
        v.verify(mint(signer=other))
    # a valid signature over non-canonical JSON is rejected too (one byte string per claim set)
    raw = b'{"v": 1}'
    with pytest.raises(GrantError):
        v.verify(f"uaoag1.{_b64e(raw)}.{_b64e(SIGNER._key.sign(b'uaoag1.' + raw))}")
    assert _b64d(_b64e(b"abc")) == b"abc"


def test_verifier_enforces_the_validity_window():
    v = GrantVerifier({SIGNER.kid: SIGNER.public_key}, max_ttl=600, clock_skew=30)
    t = time.time()
    with pytest.raises(GrantError) as exc:
        v.verify(mint(now=t - 1000, ttl=300))
    assert exc.value.code == "APPROVAL_EXPIRED"
    with pytest.raises(GrantError) as exc:
        v.verify(mint(now=t + 120))                                             # issued in the future
    assert exc.value.code == "APPROVAL_INVALID"
    with pytest.raises(GrantError) as exc:
        v.verify(mint(ttl=3600))                                                # longer than max_ttl
    assert exc.value.code == "APPROVAL_INVALID"
    assert v.verify(mint(now=t - 310, ttl=300))["approval_id"] == "apv_1"       # within the clock skew


def test_binding_compares_every_field_exactly():
    claims = GrantVerifier({SIGNER.kid: SIGNER.public_key}).verify(mint(value=800))
    check_binding(claims, {"request_id": "r1", "input": {"tag": TAG, "value": 800.0}})
    for exp in ({"request_id": "r2"}, {"site": "plant-2"}, {"input": {"value": 801}}, {"input": {"tag": "x"}},
                {"input": {"missing": 1}}, {"operation": "write_status"}):
        with pytest.raises(GrantError) as exc:
            check_binding(claims, exp)
        assert exc.value.code == "APPROVAL_MISMATCH"


def test_signing_key_file_is_private_and_never_overwritten(tmp_path):
    info = generate_key_file(tmp_path / "k")
    assert oct(os.stat(tmp_path / "k").st_mode & 0o777) == "0o600"
    signer = GrantSigner.from_file(tmp_path / "k")
    assert signer.kid == info["kid"] and signer.public_key == info["public_key"]
    with pytest.raises(FileExistsError):
        generate_key_file(tmp_path / "k")
    # Negative test: deliberately make the temporary key group-readable (never world-readable) to prove
    # GrantSigner refuses it. CodeQL py/overly-permissive-file alert on this line is dismissed as "used in tests".
    os.chmod(tmp_path / "k", 0o640)
    with pytest.raises(ValueError):
        GrantSigner.from_file(tmp_path / "k")


# ---------------------------------------------------------------------------- gateway enforcement
def test_gateway_refuses_unsigned_or_forged_approval_references(tmp_path):
    gw, plant = gateway(tmp_path)
    # Regression: an invented approval_ref used to be enough.
    assert code_of(lambda: do_write(gw, approval_ref="apv_invented")) == "APPROVAL_REQUIRED"
    assert code_of(lambda: do_write(gw, approval_ref="apv_1", approval_grant="uaoag1.e30.AAAA")) == "APPROVAL_INVALID"
    assert code_of(lambda: do_write(gw, approval_grant=mint(signer=GrantSigner(Ed25519PrivateKey.generate())))) \
        == "APPROVAL_INVALID"
    assert plant.machines["L1.M1"].speed_setpoint == 600.0                      # nothing reached the plant


@pytest.mark.parametrize("grant_kw,write_kw", [
    ({"value": 900}, {"value": 800}),                       # value differs from the approved one
    ({"tag": "L1.M1.other_setpoint"}, {}),                  # tag differs
    ({"rid": "r-other"}, {}),                               # grant for another request
    ({"site": "plant-2"}, {}),                              # grant for another site's gateway
    ({"operation": "write_status"}, {}),                    # grant for another operation
])
def test_gateway_refuses_grants_bound_to_something_else(tmp_path, grant_kw, write_kw):
    gw, plant = gateway(tmp_path)
    assert code_of(lambda: do_write(gw, **{"value": 800, **write_kw}, approval_grant=mint(**grant_kw))) \
        == "APPROVAL_MISMATCH"
    assert plant.machines["L1.M1"].speed_setpoint == 600.0


def test_gateway_refuses_expired_grants_and_mismatching_refs(tmp_path):
    gw, _ = gateway(tmp_path)
    assert code_of(lambda: do_write(gw, approval_grant=mint(now=time.time() - 1000))) == "APPROVAL_EXPIRED"
    assert code_of(lambda: do_write(gw, approval_ref="apv_9", approval_grant=mint())) == "APPROVAL_MISMATCH"


def test_one_approval_authorises_one_request_even_across_restarts(tmp_path):
    import requests

    def http_write(url, value, rid, grant, ref=None):
        body = {"tag": TAG, "value": value, "request_id": rid, "approval_grant": grant}
        if ref:
            body["approval_ref"] = ref
        r = requests.post(url + "/ot/v1/write", json=body, headers={"Authorization": f"Bearer {WRITER}"}, timeout=5)
        return r.status_code, r.json()

    gw, plant = gateway(tmp_path)
    server = serve(gw)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        st, res = http_write(url, 800, "r1", mint(), "apv_1")
        assert st == 200 and res["approval_ref"] == "apv_1" and plant.machines["L1.M1"].speed_setpoint == 800
        time.sleep(1.05)
        # a second grant for the same approval but a different request: refused
        st, res = http_write(url, 850, "r2", mint(850, "r2"))
        assert st == 403 and res["error"]["code"] == "APPROVAL_REUSED"
        rec = [r for r in gw.audit.records if r["outcome"] == "allowed"][-1]
        assert rec["detail"]["approval_ref"] == "apv_1" and len(rec["detail"]["approval_grant_sha256"]) == 64
    finally:
        server.shutdown()

    # restart: same audit log, fresh plant -> the applied request is known and is not applied again
    gw2, plant2 = gateway(tmp_path)
    server = serve(gw2)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        st, again = http_write(url, 800, "r1", mint(), "apv_1")
        assert st == 200 and again["replayed"] is True and plant2.machines["L1.M1"].speed_setpoint == 600.0
        assert gw2.write_status(gw2.authenticate(f"Bearer {WRITER}"), "r1")["applied"] is True
        st, res = http_write(url, 850, "r3", mint(850, "r3"))
        assert st == 403 and res["error"]["code"] == "APPROVAL_REUSED"
        assert gw2.audit.verify()["ok"]
    finally:
        server.shutdown()


# ---------------------------------------------------------------------------- control plane issues grants
@pytest.fixture
def signed_env(store_url, tmp_path):
    key = generate_key_file(tmp_path / "approval.key")
    e = Env(store_url, dataclasses.replace(FAST, approval_signing_key_file=key["key_file"]))
    e.coordinator("A")
    e.key = key
    yield e
    e.close()


STEP = {"id": "s", "capability": "uao.builtin.text-normalizer", "operation": "normalize", "input": {"text": "x"},
        "requires_approval": True}


def _approved_dispatch(env):
    sub = env.user("acme", ["submitter"])
    wf_id = env.cp.submit_workflow(sub, {"goal": "g", "tenant_id": "acme", "steps": [STEP]})["workflow_id"]
    deadline = time.time() + 10
    while time.time() < deadline and not env.cp.list_approvals(env.admin):
        env.tick()
    [apr] = env.cp.list_approvals(env.admin)
    env.cp.decide_approval(env.user("acme", ["approver"]), apr["approval_id"], "approve", scope=apr["scope_hash"])
    nid, node = env.node()
    items = []
    while time.time() < deadline and not items:
        env.tick()
        items = env.cp.claim(node, nid, 1) or []
    return wf_id, apr, items[0]


def test_control_plane_signs_a_grant_bound_to_the_approved_dispatch(signed_env):
    wf_id, apr, item = _approved_dispatch(signed_env)
    claims = GrantVerifier({signed_env.key["kid"]: signed_env.key["public_key"]}).verify(item["approval_grant"])
    assert claims["approval_id"] == apr["approval_id"] and claims["workflow_id"] == wf_id
    assert claims["request_id"] == item["idempotency_key"] and claims["input"] == item["input"]
    assert claims["operation"] == "normalize" and claims["exp"] - claims["iat"] == pytest.approx(900.0)


def test_no_grant_without_a_signing_key_or_an_approved_approval(signed_env):
    from uao.distributed.coordinator import Coordinator

    assert Coordinator(signed_env.store, FAST, "no-key")._grant_signer is None   # no key configured: no grants
    # a dispatch for a task without an APPROVED approval never gets a grant, even with a key
    wf = signed_env.cp.submit_workflow(signed_env.admin, {"goal": "g", "tenant_id": "acme",
                                                          "steps": [{**STEP, "requires_approval": False}]})
    nid, node = signed_env.node()
    items, deadline = [], time.time() + 10
    while time.time() < deadline and not items:
        signed_env.tick()
        items = signed_env.cp.claim(node, nid, 1) or []
    [item] = items
    assert item["workflow_id"] == wf["workflow_id"] and "approval_grant" not in item


def test_keygen_cli_creates_a_key_the_gateway_config_accepts(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path

    from uao.ot.gateway import load_config

    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    out = subprocess.run([sys.executable, "-m", "uao.cli", "approval-keygen", "--out", str(tmp_path / "k.pem")],
                         capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    info = json.loads(out.stdout.strip().splitlines()[-1])
    assert "PRIVATE" not in out.stdout and oct(os.stat(tmp_path / "k.pem").st_mode & 0o777) == "0o600"
    cfg = {"mode": "advisory-write", "site": "plant-1",
           "clients": [{"name": "w", "token_sha256": sha256_hex(WRITER), "scopes": ["write"]}],
           "read_allowlist": ["L1.*"], "write_allowlist": [{"tag": TAG, "min": 0, "max": 1}],
           "approval_public_keys": {info["kid"]: info["public_key"]}}
    assert load_config(cfg)["approval_public_keys"] == {info["kid"]: info["public_key"]}
    again = subprocess.run([sys.executable, "-m", "uao.cli", "approval-keygen", "--out", str(tmp_path / "k.pem")],
                           capture_output=True, text=True, env=env, timeout=60)
    assert again.returncode != 0                                           # never overwrites an existing key
