"""Test harness for the distributed runtime: real processes, real HTTP, real DBs.

* Stores: SQLite file, and PostgreSQL when ``UAO_TEST_PG_URL`` is set (CI uses a
  postgres:16 service container) or the optional ``pgserver`` package is
  installed locally. Each test gets a fresh database.
* Control-plane replicas and workers run as separate OS processes so that
  ``kill -9``, ``SIGSTOP``/``SIGCONT`` and network cuts are real.
* ``TcpProxy`` sits between a worker and the control plane to simulate an
  inter-site network partition.
* ``EffectSink`` is an external system that records every side effect it
  receives, so "no duplicate effects" is measured at the receiving side.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import requests

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

FAST_ENV = {
    "UAO_LEASE_TTL": "2.0",
    "UAO_PARTITION_TTL": "1.5",
    "UAO_NODE_TTL": "4.0",
    "UAO_TICK_INTERVAL": "0.1",
    "UAO_PARTITIONS": "8",
    "UAO_RETRY_BASE": "0.1",
    "UAO_RETRY_CAP": "0.5",
    "UAO_PG_IDLE_TX_TIMEOUT_MS": "4000",
    "UAO_PG_LOCK_TIMEOUT_MS": "3000",
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_until(fn: Callable[[], Any], timeout: float = 20.0, interval: float = 0.1, msg: str = "") -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001 - polling
            last = exc
        time.sleep(interval)
    raise AssertionError(f"timeout waiting for {msg or fn}: last={last!r}")


# ---------------------------------------------------------------------- stores
_PG_ADMIN: str | None = None


def pg_admin_url() -> str | None:
    global _PG_ADMIN
    if _PG_ADMIN:
        return _PG_ADMIN
    url = os.environ.get("UAO_TEST_PG_URL")
    if url:
        _PG_ADMIN = url
        return url
    try:
        import pgserver  # type: ignore

        _PG_ADMIN = pgserver.get_server("/tmp/agent_a_pg", cleanup_mode=None).get_uri()
        return _PG_ADMIN
    except Exception:
        return None


_CREATED_DBS: list[str] = []


def drop_test_databases() -> tuple[int, list[str]]:
    """Drop every per-test PostgreSQL database created by this process.

    Each PostgreSQL-backed test gets its own ``uao_t_*`` database. They used to be
    left behind, and repeated local runs filled the disk (about 1,200 databases /
    11 GB on PG16). Called from ``pytest_sessionfinish``; ``WITH (FORCE)`` closes
    connections a test may still hold. Failures are reported, never raised.
    """
    admin = pg_admin_url()
    if not admin or not _CREATED_DBS:
        return 0, []
    import psycopg

    dropped, failed = 0, []
    with psycopg.connect(admin, autocommit=True) as conn:
        while _CREATED_DBS:
            name = _CREATED_DBS.pop()
            try:
                conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
                dropped += 1
            except Exception as exc:  # pragma: no cover - diagnostic only
                failed.append(f"{name}: {exc}")
    return dropped, failed


def new_store_url(kind: str, tmp_path: Path) -> str:
    if kind == "sqlite":
        return f"sqlite:///{tmp_path / 'uao.db'}"
    admin = pg_admin_url()
    assert admin, "postgres not available"
    import psycopg

    name = "uao_t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    _CREATED_DBS.append(name)
    if "?" in admin:
        base, query = admin.split("?", 1)
        return base.rsplit("/", 1)[0] + "/" + name + "?" + query
    return admin.rsplit("/", 1)[0] + "/" + name


# ---------------------------------------------------------------------- processes
def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(FAST_ENV)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["UAO_LOG_LEVEL"] = env.get("UAO_TEST_LOG_LEVEL", "INFO")
    if extra:
        env.update(extra)
    return env


class Proc:
    def __init__(self, args: list[str], log_path: Path, env: dict[str, str]) -> None:
        self.args = args
        self.log_path = log_path
        self.env = env
        self.proc: subprocess.Popen | None = None

    def start(self) -> "Proc":
        self.log = open(self.log_path, "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "uao.cli", *self.args], stdout=self.log,
                                     stderr=subprocess.STDOUT, env=self.env, cwd=str(ROOT))
        return self

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def kill(self) -> None:
        if self.alive:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(10)

    def stop(self) -> None:
        if self.alive:
            self.proc.send_signal(signal.SIGCONT)
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)

    def pause(self) -> None:
        self.proc.send_signal(signal.SIGSTOP)

    def resume(self) -> None:
        self.proc.send_signal(signal.SIGCONT)

    def output(self) -> str:
        try:
            return self.log_path.read_text(errors="replace")
        except FileNotFoundError:
            return ""


class Cluster:
    """N control-plane replica processes over one store, plus worker processes."""

    def __init__(self, store_url: str, workdir: Path, *, env: dict[str, str] | None = None) -> None:
        self.store_url = store_url
        self.workdir = workdir
        self.extra_env = env or {}
        self.token_file = workdir / "admin.tok"
        self.replicas: list[tuple[Proc, str]] = []
        self.workers: dict[str, Proc] = {}

    # replicas -----------------------------------------------------------------
    def start_replica(self, name: str | None = None, **env: str) -> str:
        port = free_port()
        name = name or f"r{len(self.replicas)}"
        proc = Proc(["server", "--store", self.store_url, "--port", str(port), "--replica-id", name],
                    self.workdir / f"{name}.log",
                    _env({"UAO_BOOTSTRAP_TOKEN_FILE": str(self.token_file), **self.extra_env, **env})).start()
        url = f"http://127.0.0.1:{port}"
        self.replicas.append((proc, url))
        wait_until(lambda: requests.get(url + "/v1/health", timeout=1).ok, 30, msg=f"replica {name} up")
        wait_until(lambda: self.token_file.exists() and self.token_file.read_text(), 10, msg="bootstrap token")
        return url

    @property
    def urls(self) -> list[str]:
        return [u for p, u in self.replicas if p.alive]

    def replica(self, name: str) -> Proc:
        return next(p for p, _ in self.replicas if p.args[-1] == name)

    def api(self, token: str | None = None) -> "Api":
        return Api(self.urls, token or self.token_file.read_text().strip())

    # workers ------------------------------------------------------------------
    def enroll(self, *, pool: str = "default", site: str = "*", trust: str = "standard", tenant: str | None = None,
               labels: dict | None = None) -> Path:
        res = self.api().post("/v1/admin/enrollment-tokens", {"pool": pool, "site": site, "trust": trust,
                                                               "tenant_id": tenant, "labels": labels or {}})
        path = self.workdir / f"enroll-{uuid.uuid4().hex[:8]}.tok"
        path.write_text(res["enrollment_token"])
        return path

    def start_worker(self, name: str, *, servers: list[str] | None = None, pool: str = "default", site: str = "*",
                     slots: int = 2, env: dict[str, str] | None = None, version: str = "0.2.0",
                     extra_args: list[str] | None = None, enroll: bool = True, tenant: str | None = None,
                     trust: str = "standard") -> Proc:
        cred = self.workdir / f"{name}.cred.json"
        args = ["worker", "--credential-file", str(cred), "--name", name, "--slots", str(slots),
                "--version", version, "--spool", str(self.workdir / f"{name}.spool.db")]
        for s in servers or self.urls:
            args += ["--server", s]
        if enroll and not cred.exists():
            args += ["--enrollment-token-file", str(self.enroll(pool=pool, site=site, tenant=tenant, trust=trust))]
        args += extra_args or []
        proc = Proc(args, self.workdir / f"{name}.log", _env({**self.extra_env, **(env or {})})).start()
        self.workers[name] = proc
        wait_until(lambda: cred.exists(), 20, msg=f"worker {name} credential")
        return proc

    def node_id(self, name: str) -> str:
        return json.loads((self.workdir / f"{name}.cred.json").read_text())["node_id"]

    def close(self) -> None:
        for proc in self.workers.values():
            proc.stop()
        for proc, _ in self.replicas:
            proc.stop()

    def logs(self) -> str:
        out = []
        for name, proc in self.workers.items():
            out.append(f"===== worker {name}\n" + proc.output()[-4000:])
        for proc, url in self.replicas:
            out.append(f"===== replica {proc.args[-1]} {url}\n" + proc.output()[-4000:])
        return "\n".join(out)


class Api:
    def __init__(self, urls: list[str], token: str) -> None:
        self.urls = urls
        self.token = token
        self._i = 0

    def _url(self) -> str:
        self._i += 1
        return self.urls[self._i % len(self.urls)]

    def request(self, method: str, path: str, body: dict | None = None, expect: int | None = 200, **kw: Any) -> Any:
        last = None
        for _ in range(max(3, len(self.urls))):
            try:
                resp = requests.request(method, self._url() + path, json=body, timeout=10,
                                        headers={"Authorization": f"Bearer {self.token}", **kw.get("headers", {})})
                break
            except requests.RequestException as exc:
                last = exc
        else:
            raise AssertionError(f"no replica reachable: {last}")
        if expect is not None:
            assert resp.status_code == expect, f"{method} {path}: {resp.status_code} {resp.text}"
        return resp.json() if resp.content else None

    def get(self, path: str, **kw: Any) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict | None = None, **kw: Any) -> Any:
        return self.request("POST", path, body or {}, **kw)

    def workflow(self, wf_id: str) -> dict:
        return self.get(f"/v1/workflows/{wf_id}")

    def wait_workflow(self, wf_id: str, statuses: tuple[str, ...] = ("SUCCEEDED",), timeout: float = 30) -> dict:
        terminal = {"SUCCEEDED", "FAILED", "CANCELED", "COMPENSATED"}

        def _done() -> dict | None:
            wf = self.workflow(wf_id)
            return wf if wf["status"] in terminal | set(statuses) else None

        wf = wait_until(_done, timeout, 0.2, msg=f"workflow {wf_id}")
        assert wf["status"] in statuses, json.dumps(wf, indent=1, default=str)
        return wf


# ---------------------------------------------------------------------- external systems
class EffectSink:
    """External system receiving side effects; counts *every* request it receives."""

    def __init__(self) -> None:
        self.posts: dict[str, int] = {}
        self.receipts: dict[str, str] = {}
        self.webhooks: list[dict] = []
        self.fail_webhooks = 0
        self.always_fail_webhooks = False
        self.lock = threading.Lock()
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _json(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/effects":
                    key = self.headers.get("Idempotency-Key", "")
                    with sink.lock:
                        sink.posts[key] = sink.posts.get(key, 0) + 1
                        sink.receipts.setdefault(key, "rcpt-" + uuid.uuid4().hex[:8])
                        receipt = sink.receipts[key]
                    self._json(200, {"receipt": receipt})
                elif self.path == "/webhook":
                    with sink.lock:
                        if sink.always_fail_webhooks or sink.fail_webhooks > 0:
                            sink.fail_webhooks -= 1
                            self._json(503, {"error": "unavailable"})
                            return
                        sink.webhooks.append(body)
                    self._json(200, {"ok": True})
                else:
                    self._json(404, {})

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/effects/"):
                    key = self.path.split("/effects/", 1)[1]
                    with sink.lock:
                        receipt = sink.receipts.get(key)
                    if receipt:
                        self._json(200, {"receipt": receipt})
                    else:
                        self._json(404, {"applied": False})
                else:
                    self._json(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


class TcpProxy:
    """Forwarding proxy whose link can be cut to simulate a site partition."""

    def __init__(self, target_port: int) -> None:
        self.target_port = target_port
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.connected = True
        self.conns: list[socket.socket] = []
        self.lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            if not self.connected:
                client.close()
                continue
            try:
                upstream = socket.create_connection(("127.0.0.1", self.target_port), timeout=5)
            except OSError:
                client.close()
                continue
            with self.lock:
                self.conns += [client, upstream]
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    def _pipe(self, a: socket.socket, b: socket.socket) -> None:
        try:
            while True:
                data = a.recv(65536)
                if not data or not self.connected:
                    break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.close()
                except OSError:
                    pass

    def cut(self) -> None:
        self.connected = False
        with self.lock:
            for s in self.conns:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                    s.close()
                except OSError:
                    pass
            self.conns.clear()

    def restore(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.cut()
        self.sock.close()
