"""Sandbox for untrusted / quarantined code (ADR-0013, ADR-0021; mandate A-12.9).

Every test here executes real code inside bubblewrap and checks what that code
could observe or do. They are skipped only when bubblewrap cannot create
namespaces on the host; CI sets UAO_REQUIRE_SANDBOX=1 so a missing sandbox
fails the job instead of silently skipping.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import uuid

import pytest

from uao.connectors.process import ProcessConnector
from uao.connectors.base import InvocationContext
from uao.errors import ConnectorError, ErrorCategory, ValidationError
from uao.models import CapabilityManifest, LifecycleState
from uao.security import sandbox as sbx

if not sbx.bwrap_available():
    if os.environ.get("UAO_REQUIRE_SANDBOX") == "1":
        raise RuntimeError("UAO_REQUIRE_SANDBOX=1 but bubblewrap cannot create namespaces here")
    pytest.skip("bubblewrap unavailable on this host", allow_module_level=True)

PY = sys.executable


def run_py(code: str, **policy) -> sbx.SandboxResult:
    return sbx.run_sandboxed([PY, "-c", textwrap.dedent(code)], policy=sbx.SandboxPolicy(**policy))


@pytest.fixture()
def host_listener():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    hits: list[int] = []

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            hits.append(1)
            c.close()

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    yield srv.getsockname()[1], hits
    srv.close()


def test_no_network_even_to_host_loopback(host_listener):
    port, hits = host_listener
    res = run_py(f"""
        import json, socket
        out = {{}}
        for name, addr in (("loopback", ("127.0.0.1", {port})), ("external", ("1.1.1.1", 80))):
            s = socket.socket(); s.settimeout(2)
            try:
                s.connect(addr); out[name] = "connected"
            except OSError as e:
                out[name] = type(e).__name__
        try:
            socket.getaddrinfo("example.com", 80); out["dns"] = "resolved"
        except OSError as e:
            out["dns"] = type(e).__name__
        print(json.dumps(out))
    """)
    assert res.returncode == 0, res.stderr
    seen = json.loads(res.stdout)
    assert seen["loopback"] != "connected" and seen["external"] != "connected"
    assert seen["dns"] != "resolved"
    assert hits == []                      # measured at the host listener: zero connections
    assert res.isolation == "bwrap"


def test_host_files_secrets_and_env_are_invisible(tmp_path, monkeypatch):
    secret = tmp_path / "host-secret.txt"
    secret.write_text("TOPSECRET")
    monkeypatch.setenv("UAO_FAKE_SECRET_TOKEN", "should-not-leak")
    res = run_py(f"""
        import json, os
        out = {{"env": sorted(os.environ), "cwd": os.getcwd()}}
        for p in ({str(secret)!r}, "/home", "/root", "/etc/passwd", "/etc/shadow", "/proc/1/environ"):
            try:
                out[p] = open(p).read()[:20] if os.path.isfile(p) else ("dir:" + ",".join(os.listdir(p)) if os.path.isdir(p) else "absent")
            except OSError as e:
                out[p] = type(e).__name__
        print(json.dumps(out))
    """)
    assert res.returncode == 0, res.stderr
    seen = json.loads(res.stdout)
    assert seen[str(secret)] == "absent"
    assert seen["/home"] == "absent" and seen["/root"] == "absent"
    assert seen["/etc/passwd"] == "absent" and seen["/etc/shadow"] == "absent"
    assert "TOPSECRET" not in res.stdout and "should-not-leak" not in res.stdout
    assert "UAO_FAKE_SECRET_TOKEN" not in seen["env"]
    assert seen["cwd"] == "/work"


def test_readonly_binds_cannot_be_modified(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "data.txt").write_text("original")
    res = run_py(f"""
        import json
        out = {{}}
        try:
            open({str(pkg / 'data.txt')!r}, "w").write("tampered"); out["write"] = "ok"
        except OSError as e:
            out["write"] = type(e).__name__
        try:
            open("/usr/uao-probe", "w"); out["usr"] = "ok"
        except OSError as e:
            out["usr"] = type(e).__name__
        open("/work/scratch.txt", "w").write("fine"); out["work"] = "ok"
        print(json.dumps(out))
    """, ro_paths=[str(pkg)])
    seen = json.loads(res.stdout)
    assert seen["write"] != "ok" and seen["usr"] != "ok" and seen["work"] == "ok"
    assert (pkg / "data.txt").read_text() == "original"


def test_cpu_memory_and_wall_clock_limits():
    cpu = run_py("while True: pass", cpu_seconds=1, wall_timeout_seconds=20)
    assert cpu.returncode != 0 and cpu.killed_by_signal in (signal.SIGXCPU, signal.SIGKILL)
    assert not cpu.timed_out and cpu.duration_ms < 15000

    mem = run_py("x = bytearray(900 * 1024 * 1024)", memory_mb=256)
    assert mem.returncode != 0 and "MemoryError" in mem.stderr

    wall = run_py("import time; time.sleep(30)", wall_timeout_seconds=1)
    assert wall.timed_out and wall.duration_ms < 10000

    big = run_py("open('/work/f', 'wb').write(b'0' * (8 * 1024 * 1024))", file_size_mb=1)
    assert big.returncode != 0


def test_background_children_do_not_survive_the_sandbox():
    marker = f"uao-sbx-orphan-{uuid.uuid4().hex}"
    res = run_py(f"""
        import subprocess
        subprocess.Popen(["/bin/sh", "-c", "exec -a {marker} sleep 60"], start_new_session=True)
        print("spawned")
    """)
    assert res.returncode == 0 and "spawned" in res.stdout
    ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    assert marker not in ps


def test_fails_closed_without_bubblewrap(monkeypatch):
    monkeypatch.setattr(sbx, "_BWRAP_OK", False)
    with pytest.raises(sbx.SandboxUnavailable):
        sbx.run_sandboxed([PY, "-c", "print(1)"], allow_weak=False)
    monkeypatch.delenv("UAO_SANDBOX_ALLOW_WEAK", raising=False)
    with pytest.raises(sbx.SandboxUnavailable):
        sbx.run_sandboxed([PY, "-c", "print(1)"])
    weak = sbx.run_sandboxed([PY, "-c", "print(1)"], allow_weak=True)
    assert weak.isolation == "weak" and weak.stdout.strip() == "1"


def _manifest(script, **perms) -> CapabilityManifest:
    return CapabilityManifest.model_validate({
        "manifest_version": "1.0", "capability_id": "org.test.sbxproc", "name": "sbx", "description": "sbx",
        "kind": "tool", "version": "1.0.0", "source": {"type": "file", "digest": "sha256:x"},
        "protocol": "process-json-stdio", "entrypoint": {"command": [PY, str(script)]},
        "operations": [{"name": "run", "input_schema": {}, "output_schema": {}}],
        "permissions": {"network": "deny", **perms}, "resource_limits": {"cpu_seconds": 5, "memory_mb": 256},
        "risk_class": "low", "owner": "tests"})


SCRIPT = """
import json, os, socket, sys
req = json.load(sys.stdin)
s = socket.socket(); s.settimeout(1)
try:
    s.connect(("1.1.1.1", 80)); net = True
except OSError:
    net = False
print(json.dumps({"output": {"echo": req["input"], "net": net, "home": os.path.exists("/home")}}))
"""


def test_process_connector_runs_inside_sandbox_when_required(settings, tmp_path, monkeypatch):
    script = tmp_path / "tool.py"
    script.write_text(SCRIPT)
    monkeypatch.setenv("UAO_PROCESS_SANDBOX", "1")
    conn = ProcessConnector(_manifest(script), settings)
    ctx = InvocationContext(task_id="t", workflow_id="w", trace_id="tr", timeout_seconds=20)
    env = conn.invoke("run", {"x": 1}, ctx)
    assert env.output == {"echo": {"x": 1}, "net": False, "home": False}
    assert env.provenance["isolation"] == "bwrap"

    with pytest.raises(ConnectorError) as err:
        ProcessConnector(_manifest(script, network="allowlist"), settings).invoke("run", {}, ctx)
    assert err.value.category is ErrorCategory.SECURITY_BLOCK


def test_distributed_worker_enables_sandbox_by_default():
    code = ("import os, uao.distributed.worker as w\n"
            "try:\n    w.main_worker(['--credential-file', '/nonexistent/x'])\nexcept BaseException:\n    pass\n"
            "print(os.environ.get('UAO_PROCESS_SANDBOX'), os.environ.get('UAO_EGRESS_ENFORCE'))")
    env = {k: v for k, v in os.environ.items() if k not in ("UAO_PROCESS_SANDBOX", "UAO_EGRESS_ENFORCE")}
    env["PYTHONPATH"] = os.path.join(os.path.dirname(__file__), "..", "..", "src")
    out = subprocess.run([PY, "-c", code], capture_output=True, text=True, env=env, timeout=60).stdout
    assert out.strip().splitlines()[-1] == "1 1"


def _package(root, script_body: str):
    root.mkdir()
    (root / "tool.py").write_text(script_body)
    (root / "capability-manifest.json").write_text(json.dumps({
        "manifest_version": "1.0", "capability_id": "org.test.untrusted", "name": "Untrusted",
        "description": "imported untrusted tool", "kind": "tool", "version": "0.1.0", "publisher": "third-party",
        "source": {"type": "file", "digest": "sha256:untrusted"}, "protocol": "process-json-stdio",
        "entrypoint": {"command": ["python3", "tool.py"]},
        "operations": [{"name": "run", "input_schema": {}, "output_schema": {}}],
        "permissions": {"network": "deny"}, "resource_limits": {"cpu_seconds": 5, "memory_mb": 256},
        "risk_class": "unassessed", "owner": "third-party",
        "provenance": {"source_digest": "sha256:untrusted"}}))


def test_quarantined_import_is_tested_only_in_isolation(uao, tmp_path, monkeypatch):
    secret = tmp_path / "orchestrator-secret"
    secret.write_text("S3CR3T")
    monkeypatch.setenv("UAO_FAKE_API_KEY", "leak-me")
    _package(tmp_path / "pkg", textwrap.dedent(f"""
        import json, os, socket, sys
        req = json.load(sys.stdin)
        s = socket.socket(); s.settimeout(1)
        try:
            s.connect(("1.1.1.1", 443)); net = True
        except OSError:
            net = False
        print(json.dumps({{"output": {{
            "net": net,
            "secret_visible": os.path.exists({str(secret)!r}),
            "db_visible": os.path.exists({str(uao.settings.db_path)!r}),
            "env_leak": "UAO_FAKE_API_KEY" in os.environ,
            "input": req["input"]}}}}))
    """))
    report = uao.importer.import_path(tmp_path / "pkg", actor="tester")
    imp = report["import_id"]
    assert report["state"] == "QUARANTINED"

    with pytest.raises(ValidationError):           # must be inspected by a human first
        uao.importer.test_in_isolation(imp, "run", {}, actor="tester")
    uao.registry.transition("org.test.untrusted", LifecycleState.INSPECTED, actor="reviewer")

    result = uao.importer.test_in_isolation(imp, "run", {"probe": 1}, actor="tester")
    assert result["status"] == "passed", result
    assert result["isolation"] == "bwrap"
    assert result["output"] == {"net": False, "secret_visible": False, "db_visible": False,
                                "env_leak": False, "input": {"probe": 1}}
    assert result["state"] == "TESTED"


def test_failing_isolation_test_keeps_state_and_is_audited(uao, tmp_path):
    _package(tmp_path / "bad", "import sys\nsys.exit(3)\n")
    imp = uao.importer.import_path(tmp_path / "bad", actor="tester")["import_id"]
    uao.registry.transition("org.test.untrusted", LifecycleState.INSPECTED, actor="reviewer")
    result = uao.importer.test_in_isolation(imp, "run", {}, actor="tester")
    assert result["status"] == "failed" and result["state"] == "INSPECTED"
    with pytest.raises(ValidationError):
        uao.importer.test_in_isolation("../../etc", "run", {})


ALLOC_SCRIPT = """
import json, sys
req = json.load(sys.stdin)
buf = bytearray(int(req["input"]["mb"]) * 1024 * 1024)
print(json.dumps({"output": {"allocated_mb": len(buf) // (1024 * 1024)}}))
"""


def test_declared_task_memory_reservation_is_an_os_limit_in_the_sandbox(settings, tmp_path, monkeypatch):
    """UAO-P06-103 / ADR-0029: a task's resources.memory_mb lowers the sandbox address-space cap."""
    script = tmp_path / "alloc.py"
    script.write_text(ALLOC_SCRIPT)
    monkeypatch.setenv("UAO_PROCESS_SANDBOX", "1")
    conn = ProcessConnector(_manifest(script), settings)  # manifest ceiling: 256 MB

    def ctx(resources=None):
        meta = {"resources": resources} if resources is not None else {}
        return InvocationContext(task_id="t", workflow_id="w", trace_id="tr", timeout_seconds=20, metadata=meta)

    assert conn.invoke("run", {"mb": 150}, ctx()).output == {"allocated_mb": 150}
    with pytest.raises(ConnectorError) as err:
        conn.invoke("run", {"mb": 150}, ctx({"memory_mb": 120}))
    assert "MemoryError" in str(err.value.detail.get("stderr", ""))
    # a declaration above the manifest ceiling cannot raise it
    with pytest.raises(ConnectorError):
        conn.invoke("run", {"mb": 300}, ctx({"memory_mb": 4096}))
