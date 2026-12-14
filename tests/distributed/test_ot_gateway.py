"""OT gateway safety properties (ADR-0019, mandate A-8). Simulator backend only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from uao.ot.gateway import ConfigError, Gateway, load_config, serve, sha256_hex
from uao.ot.plant import Plant, PlantConsole
from uao.security.approval_grant import GrantSigner

READER, WRITER, AUDITOR = "reader-token-test-only", "writer-token-test-only", "auditor-token-test-only"
ROOT = Path(__file__).resolve().parents[2]
# Test-only signing key: stands in for the control plane's approval-grant key (ADR-0027).
SIGNER = GrantSigner(Ed25519PrivateKey.generate())


def grant(tag, value, rid, approval="apv_1", *, site="plant-1", operation="write_setpoint", ttl=300.0, now=None,
          signer=SIGNER):
    return signer.issue({"approval_id": approval, "tenant_id": "acme", "workflow_id": "wf_t", "task_id": "tsk_t",
                         "capability_id": "acme.ot.test", "operation": operation, "site": site, "request_id": rid,
                         "input": {"tag": tag, "value": value, "reason": "test"}}, ttl=ttl, now=now)


def base_config(**over):
    cfg = {
        "gateway_id": "gw-test", "site": "plant-1", "mode": "advisory-write",
        "clients": [
            {"name": "uao-reader", "token_sha256": sha256_hex(READER), "scopes": ["read"]},
            {"name": "uao-writer", "token_sha256": sha256_hex(WRITER), "scopes": ["read", "write"]},
            {"name": "auditor", "token_sha256": sha256_hex(AUDITOR), "scopes": ["audit"]},
        ],
        "read_allowlist": ["L1.*.temperature", "L1.*.speed_rpm", "L1.*.speed_setpoint", "L1.*.state",
                           "L1.*.interlock_ok", "L1.*.interlock_reason"],
        "write_allowlist": [{"tag": "L1.M1.speed_setpoint", "min": 100, "max": 1200, "max_step": 300}],
        "min_write_interval_seconds": 1,
        "approval_public_keys": {SIGNER.kid: SIGNER.public_key},
    }
    cfg.update(over)
    return cfg


@pytest.fixture()
def gw(tmp_path):
    plant = Plant({"L1": ["M1", "M2"]})
    cfg = base_config(audit_path=str(tmp_path / "audit.jsonl"))
    gateway = Gateway(cfg, plant)
    server = serve(gateway)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    yield gateway, plant, PlantConsole(plant), url
    server.shutdown()


def call(url, method, path, token=WRITER, body=None):
    r = requests.request(method, url + path, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=5)
    return r.status_code, r.json()


def write(url, value, rid, approval="apv_1", tag="L1.M1.speed_setpoint", token=WRITER, signed=None):
    body = {"tag": tag, "value": value, "request_id": rid, "approval_ref": approval, "reason": "test"}
    if approval:
        body["approval_grant"] = signed if signed is not None else grant(tag, value, rid, approval)
    return call(url, "POST", "/ot/v1/write", token, body)


# ---------------------------------------------------------------------------- configuration
@pytest.mark.parametrize("mutation,needle", [
    ({"write_allowlist": [{"tag": "L1.M1.estop", "min": 0, "max": 1}]}, "safety tag"),
    ({"write_allowlist": [{"tag": "L1.M1.interlock_ok", "min": 0, "max": 1}]}, "safety tag"),
    ({"write_allowlist": [{"tag": "L1.*.speed_setpoint", "min": 0, "max": 1}]}, "exact tags"),
    ({"write_allowlist": [{"tag": "L1.M1.state", "min": 0, "max": 1}]}, "only setpoint"),
    ({"write_allowlist": [{"tag": "L1.M1.speed_setpoint"}]}, "numeric min and max"),
    ({"mode": "read-only"}, "mode is read-only"),
    ({"bypass_interlocks": True}, "cannot be bypassed"),
    ({"clients": [{"name": "x", "token": "plain", "token_sha256": "0" * 64, "scopes": ["read"]}]}, "plaintext"),
    ({"min_write_interval_seconds": 0.1}, "real-time"),
    ({"read_allowlist": []}, "deny by default"),
    ({"mode": "control"}, "mode must be"),
    ({"twin_horizon_seconds": 5}, "digital-twin"),
    ({"approval_public_keys": {}}, "approval_public_keys"),                       # ADR-0027
    ({"approval_public_keys": {"k": "not-base64!"}}, "invalid Ed25519"),
    ({"approval_public_keys": {"0" * 16: SIGNER.public_key}}, "does not match"),
    ({"approval_max_ttl_seconds": 7 * 86400}, "approval_max_ttl_seconds"),
    ({"approval_clock_skew_seconds": 3600}, "approval_clock_skew_seconds"),
])
def test_config_rejects_unsafe_settings(mutation, needle):
    with pytest.raises(ConfigError) as exc:
        load_config(base_config(**mutation))
    assert needle in str(exc.value)


def test_default_mode_is_read_only():
    cfg = base_config()
    cfg.pop("mode")
    cfg.pop("write_allowlist")
    assert load_config(cfg)["mode"] == "read-only"


# ---------------------------------------------------------------------------- reads
def test_read_allowlist_auth_and_provenance(gw):
    gateway, plant, _console, url = gw
    assert requests.get(url + "/ot/v1/tags", timeout=5).status_code == 401
    assert call(url, "GET", "/ot/v1/tags", token="wrong")[0] == 401
    st, res = call(url, "POST", "/ot/v1/read", READER, {"tags": ["L1.M1.temperature", "L1.M2.state"]})
    assert st == 200 and res["values"]["L1.M2.state"]["value"] == "RUNNING"
    assert res["provenance"]["source"] == "ot:gw-test" and res["site"] == "plant-1"
    st, res = call(url, "POST", "/ot/v1/read", READER, {"tags": ["L1.M1.vibration"]})
    assert st == 403 and res["error"]["code"] == "NOT_ALLOWLISTED"
    st, tags = call(url, "GET", "/ot/v1/tags", READER)
    writable = [t["tag"] for t in tags if t["writable"]]
    assert writable == ["L1.M1.speed_setpoint"]
    assert all(t["tag"].split(".")[-1] != "estop" for t in tags)  # not even listed (not allowlisted)


def test_read_rate_limit(tmp_path):
    gateway = Gateway(base_config(max_reads_per_minute=3), Plant({"L1": ["M1"]}))
    client = gateway.authenticate(f"Bearer {READER}")
    for _ in range(3):
        gateway.read(client, ["L1.M1.temperature"])
    with pytest.raises(Exception) as exc:
        gateway.read(client, ["L1.M1.temperature"])
    assert getattr(exc.value, "code", "") == "RATE_LIMITED"


# ---------------------------------------------------------------------------- writes
def test_read_only_gateway_denies_writes():
    cfg = base_config(mode="read-only")
    cfg.pop("write_allowlist")
    gateway = Gateway(cfg, Plant({"L1": ["M1"]}))
    client = gateway.authenticate(f"Bearer {WRITER}")
    with pytest.raises(Exception) as exc:
        gateway.write(client, {"tag": "L1.M1.speed_setpoint", "value": 700, "request_id": "r1",
                               "approval_ref": "a"})
    assert exc.value.code == "READ_ONLY"


def test_write_policy_chain(gw):
    gateway, plant, _console, url = gw
    assert write(url, 700, "r-reader", token=READER)[1]["error"]["code"] == "SCOPE_REQUIRED"
    assert write(url, 1, "r-safety", tag="L1.M1.estop")[1]["error"]["code"] == "SAFETY_TAG_NEVER_WRITABLE"
    assert write(url, 1, "r-guard", tag="L1.M1.guard_open")[1]["error"]["code"] == "SAFETY_TAG_NEVER_WRITABLE"
    assert write(url, 700, "r-m2", tag="L1.M2.speed_setpoint")[1]["error"]["code"] == "NOT_ALLOWLISTED"
    assert write(url, 5000, "r-oob")[1]["error"]["code"] == "OUT_OF_BOUNDS"
    assert write(url, "fast", "r-bad")[1]["error"]["code"] == "BAD_VALUE"
    assert write(url, 1200, "r-step")[1]["error"]["code"] == "STEP_TOO_LARGE"  # 600 -> 1200 > 300
    assert write(url, 800, "r-noapv", approval="")[1]["error"]["code"] == "APPROVAL_REQUIRED"
    assert plant.machines["L1.M1"].speed_setpoint == 600.0  # nothing applied so far
    st, res = write(url, 800, "r-ok")
    assert st == 200 and res["accepted"] and res["applied_value"] == 800
    # idempotent replay with the same request id: no second effect, no rate-limit hit
    st, res2 = write(url, 800, "r-ok")
    assert st == 200 and res2["replayed"] is True
    # a new request inside the per-tag interval is rate limited
    # (own approval: since ADR-0027 one approval authorises one request only)
    assert write(url, 850, "r-fast", approval="apv_2")[1]["error"]["code"] == "RATE_LIMITED"
    assert call(url, "GET", "/ot/v1/writes/r-ok")[1]["applied"] is True
    assert call(url, "GET", "/ot/v1/writes/r-never")[1]["applied"] is False


@pytest.mark.parametrize("cmd", ["estop", "reset", "start", "stop", "bypass_interlock", "realtime"])
def test_command_endpoints_do_not_exist(gw, cmd):
    _gateway, plant, _console, url = gw
    st, res = call(url, "POST", f"/ot/v1/command/{cmd}", WRITER, {"machine": "L1.M1"})
    assert st == 403 and res["error"]["code"] == "NOT_SUPPORTED_BY_DESIGN"
    m = plant.machines["L1.M1"]
    assert not m.estop and not m.guard_open and m.fault == ""


def test_plant_interlocks_are_independent_of_uao(gw):
    gateway, plant, console, url = gw
    console.press_estop("L1.M1")
    plant.step(1.0)
    assert plant.read("L1.M1.state") == "STOPPED" and plant.read("L1.M1.interlock_ok") is False
    st, res = write(url, 700, "r-estop")
    assert st == 409 and res["error"]["code"] == "PLANT_REFUSED" and "ESTOP" in res["error"]["message"]
    console.release_estop("L1.M1")
    console.open_guard("L1.M1")
    time.sleep(1.05)  # per-tag write interval
    st, res = write(url, 700, "r-guard2")
    assert st == 409 and "GUARD_OPEN" in res["error"]["message"]
    console.close_guard("L1.M1")
    plant.step(1.0)
    assert plant.read("L1.M1.state") == "RUNNING"


def test_digital_twin_rejects_setpoints_that_would_trip(gw):
    gateway, plant, console, url = gw
    console.wear_bearing("L1.M1", 45.0)  # worn bearing: 600 rpm is fine, 850 rpm would overheat
    st, res = write(url, 850, "r-twin")
    assert st == 409 and res["error"]["code"] == "TWIN_REJECTED" and "OVERTEMP" in res["error"]["message"]
    assert plant.machines["L1.M1"].speed_setpoint == 600.0 and plant.machines["L1.M1"].fault == ""
    time.sleep(1.05)
    st, res = write(url, 650, "r-twin-ok")
    assert st == 200 and res["twin"]["peak_temperature"] < 90 and plant.machines["L1.M1"].speed_setpoint == 650


def test_overtemp_fault_latches_until_local_reset():
    plant = Plant({"L1": ["M1"]})
    console = PlantConsole(plant)
    console.wear_bearing("L1.M1", 80.0)
    for _ in range(40):
        plant.step(0.5)
    m = plant.machines["L1.M1"]
    assert m.fault == "OVERTEMP" and m.state == "FAULT"
    assert console.local_reset("L1.M1") is False  # still hot: reset refused
    ok, reason, _ = plant.request_setpoint("L1.M1.speed_setpoint", 300)
    assert not ok and reason == "INTERLOCK_ACTIVE:OVERTEMP"
    console.wear_bearing("L1.M1", 0.0)
    for _ in range(60):
        plant.step(0.5)
    assert m.fault == "OVERTEMP"  # cooling alone does not clear the latch
    assert console.local_reset("L1.M1") is True
    plant.step(0.5)
    assert m.state == "RUNNING"


def test_audit_chain_records_every_decision(gw, tmp_path):
    gateway, _plant, _console, url = gw
    write(url, 5000, "a-1")
    call(url, "POST", "/ot/v1/command/estop", WRITER, {})
    call(url, "POST", "/ot/v1/read", READER, {"tags": ["L1.M1.temperature"]})
    call(url, "GET", "/ot/v1/tags", token="bogus")
    assert call(url, "GET", "/ot/v1/audit", READER)[0] == 403
    st, res = call(url, "GET", "/ot/v1/audit", AUDITOR)
    assert st == 200 and res["verify"]["ok"]
    codes = [r.get("code") for r in res["records"]]
    assert {"OUT_OF_BOUNDS", "NOT_SUPPORTED_BY_DESIGN", "UNAUTHENTICATED", "SCOPE_REQUIRED"} <= set(codes)
    # the log on disk is the same chain; tampering is detected
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    assert len(lines) == len(gateway.audit.records)
    rec = json.loads(lines[0])
    rec["outcome"] = "allowed"
    lines[0] = json.dumps(rec, sort_keys=True)
    (tmp_path / "audit.jsonl").write_text("\n".join(lines) + "\n")
    from uao.ot.gateway import AuditLog
    assert AuditLog(str(tmp_path / "audit.jsonl")).verify() == {"ok": False, "broken_at": 1}


def test_gateway_runs_as_separate_process(tmp_path):
    import yaml

    cfg = base_config(backend={"type": "simulator", "lines": {"L1": ["M1"]}}, audit_path=str(tmp_path / "a.jsonl"))
    cfg_path = tmp_path / "gw.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    chk = subprocess.run([sys.executable, "-m", "uao.cli", "ot-gateway", "--config", str(cfg_path),
                          "--check-config"], capture_output=True, text=True, env=env, timeout=60)
    assert chk.returncode == 0 and json.loads(chk.stdout.strip().splitlines()[-1])["mode"] == "advisory-write"
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(base_config(write_allowlist=[{"tag": "L1.M1.estop", "min": 0, "max": 1}])))
    rej = subprocess.run([sys.executable, "-m", "uao.cli", "ot-gateway", "--config", str(bad), "--check-config"],
                         capture_output=True, text=True, env=env, timeout=60)
    assert rej.returncode == 2 and "safety tag" in rej.stdout
    port_file = tmp_path / "port"
    proc = subprocess.Popen([sys.executable, "-m", "uao.cli", "ot-gateway", "--config", str(cfg_path), "--port", "0",
                             "--port-file", str(port_file)], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while not (port_file.exists() and port_file.read_text()) and time.time() < deadline:
            time.sleep(0.1)
        url = f"http://127.0.0.1:{port_file.read_text()}"
        assert requests.get(url + "/ot/v1/health", timeout=5).json()["mode"] == "advisory-write"
        st, res = call(url, "POST", "/ot/v1/read", READER, {"tags": ["L1.M1.temperature"]})
        assert st == 200 and res["values"]["L1.M1.temperature"]["quality"] == "good"
        assert call(url, "POST", "/ot/v1/command/estop", WRITER, {})[0] == 403
    finally:
        proc.terminate()
        proc.wait(timeout=10)
