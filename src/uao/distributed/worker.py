"""Execution-plane worker node (ADR-0009).

A worker is a separate OS process (usually on another machine/site) that:

* enrolls once with a single-use enrollment token and stores its node
  credential locally (mode 0600); pool/site/trust are assigned by the
  enrollment token, not self-declared;
* *pulls* work (``claim``) only when it has a free slot, so back-pressure is
  natural and nodes behind NAT/firewalls work without inbound ports;
* heartbeats every ``lease_ttl/3``; heartbeats extend its leases and tell it
  which leases were revoked or cancelled;
* executes through the connector SDK, records non-idempotent side effects in
  the control plane's effect ledger *before* and *after* invoking them, and
  passes the task's idempotency key to the target system;
* applies the task's offline policy when the control plane is unreachable:
  ``safe_stop`` stops at the next safe point before its lease can expire (so
  the task can be re-routed without overlap), ``store_and_forward`` keeps
  working for the declared grace and spools reports locally until reconnect.

Delivery guarantees are at-least-once; duplicates are suppressed by lease
tokens (stale reports are stored but never applied) and the effect ledger.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import signal
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from ..config import Settings
from ..connectors import ConnectorRegistry, InvocationContext
from ..errors import ConnectorError, ErrorCategory, UAOError
from ..models import CapabilityManifest
from ..validation import check_operation_input, check_operation_output
from .common import new_id, new_span_id

log = logging.getLogger("uao.worker")

DEFINITELY_NOT_APPLIED = {ErrorCategory.INVALID_INPUT, ErrorCategory.UNSUPPORTED_OPERATION,
                          ErrorCategory.SECURITY_BLOCK, ErrorCategory.AUTHORIZATION, ErrorCategory.AUTHENTICATION,
                          ErrorCategory.PERMANENT_FAILURE}



def node_resources() -> dict:
    """Capacity this node offers for CPU/RAM reservations (UAO-P06-108).

    Defaults to the host's CPU count and physical memory. ``UAO_NODE_CPU`` and
    ``UAO_NODE_MEMORY_MB`` let an operator offer less (e.g. to keep headroom for
    the host); invalid values are ignored. ``cpus`` is kept for older control planes.
    """
    cpu: float = float(os.cpu_count() or 1)
    memory_mb: int | None = None
    try:
        memory_mb = int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024))
    except (AttributeError, ValueError, OSError):  # pragma: no cover - non-POSIX hosts
        memory_mb = None
    try:
        if os.environ.get("UAO_NODE_CPU"):
            cpu = max(0.0, float(os.environ["UAO_NODE_CPU"]))
        if os.environ.get("UAO_NODE_MEMORY_MB"):
            memory_mb = max(0, int(os.environ["UAO_NODE_MEMORY_MB"]))
    except ValueError:
        log.warning("ignoring invalid UAO_NODE_CPU / UAO_NODE_MEMORY_MB")
    out: dict = {"cpu": cpu, "cpus": os.cpu_count() or 1}
    if memory_mb is not None:
        out["memory_mb"] = memory_mb
    return out


class Unreachable(Exception):
    pass


class Client:
    """HTTP client with fail-over across control-plane replicas."""

    def __init__(self, servers: list[str], token: str | None = None, timeout: float = 5.0,
                 verify: bool | str = True, cert: tuple[str, str] | None = None) -> None:
        if not servers:
            raise ValueError("at least one server URL is required")
        self.servers = [s.rstrip("/") for s in servers]
        self.token = token
        self.timeout = timeout
        self.verify = verify
        self._i = 0
        self.session = requests.Session()
        if cert:
            self.session.cert = cert  # mTLS client certificate (ADR-0030)

    def call(self, method: str, path: str, body: dict | None = None) -> Any:
        last: Exception | None = None
        for _ in range(len(self.servers)):
            base = self.servers[self._i % len(self.servers)]
            headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            try:
                resp = self.session.request(method, base + path, json=body, headers=headers, timeout=self.timeout,
                                            verify=self.verify)
            except requests.RequestException as exc:
                last = exc
                self._i += 1
                continue
            if resp.status_code >= 500 or resp.status_code == 429:
                last = Unreachable(f"{resp.status_code} from {base}")
                self._i += 1
                continue
            if resp.status_code >= 400:
                raise RuntimeError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        raise Unreachable(str(last))


@dataclass
class Lease:
    item: dict
    token: str
    last_ok: float = field(default_factory=time.monotonic)
    revoked: bool = False
    cancel: bool = False

    @property
    def dispatch_id(self) -> str:
        return self.item["dispatch_id"]


class Spool:
    """Local durable spool for reports produced while the control plane is unreachable."""

    def __init__(self, path: str) -> None:
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS spool (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, body TEXT)")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def put(self, path: str, body: dict) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO spool(path, body) VALUES (?,?)", (path, json.dumps(body)))

    def flush(self, client: Client) -> int:
        sent = 0
        with self._lock:
            with self._conn() as c:
                rows = c.execute("SELECT id, path, body FROM spool ORDER BY id").fetchall()
            for row_id, path, body in rows:
                try:
                    client.call("POST", path, json.loads(body))
                except Unreachable:
                    break
                except RuntimeError as exc:  # rejected permanently: keep evidence, drop from queue
                    log.warning("spooled report rejected: %s", exc)
                with self._conn() as c:
                    c.execute("DELETE FROM spool WHERE id=?", (row_id,))
                sent += 1
        return sent

    def size(self) -> int:
        with self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM spool").fetchone()[0])


class Worker:
    def __init__(self, servers: list[str], *, credential_file: str, enrollment_token: str | None = None,
                 name: str | None = None, slots: int = 2, labels: dict | None = None,
                 capabilities: list[str] | None = None, spool_path: str | None = None, version: str = "0.2.0",
                 exit_when_drained: bool = False, verify: bool | str = True,
                 client_cert: tuple[str, str] | None = None) -> None:
        self.servers = servers
        self.credential_file = credential_file
        self.enrollment_token = enrollment_token
        self.name = name or platform.node()
        self.slots = max(1, slots)
        self.labels = labels or {}
        self.capabilities = capabilities or ["*"]
        self.version = version
        self.exit_when_drained = exit_when_drained
        self.client = Client(servers, verify=verify, cert=client_cert)
        self.spool = Spool(spool_path or (credential_file + ".spool.db"))
        self.node_id: str | None = None
        self.lease_ttl = 10.0
        self.leases: dict[str, Lease] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._draining = False
        self._pool = ThreadPoolExecutor(max_workers=self.slots, thread_name_prefix="uao-task")
        self.connectors = ConnectorRegistry(Settings.from_env())
        self.completed = 0
        self.fault = os.environ.get("UAO_FAULT", "") if os.environ.get("UAO_ENABLE_FAULT_INJECTION") == "1" else ""
        self.last_contact = time.monotonic()

    # ------------------------------------------------------------------ identity
    def register(self) -> None:
        info = {"name": self.name, "arch": platform.machine(), "version": self.version, "slots": self.slots,
                "capabilities": self.capabilities, "labels": self.labels,
                "resources": node_resources()}
        path = Path(self.credential_file)
        if path.exists():
            cred = json.loads(path.read_text())
            self.client.token = cred["token"]
            res = self.client.call("POST", "/v1/nodes/register", {"info": info})
            self.node_id = res["node_id"]
        else:
            if not self.enrollment_token:
                raise SystemExit("no credential file and no enrollment token")
            res = self.client.call("POST", "/v1/nodes/register", {"enrollment_token": self.enrollment_token,
                                                                   "info": info})
            self.node_id = res["node_id"]
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump({"node_id": res["node_id"], "token": res["token"]}, fh)
            self.client.token = res["token"]
        self.lease_ttl = float(res.get("lease_ttl", 10.0))
        log.info("node %s registered (pool=%s site=%s)", self.node_id, res.get("pool"), res.get("site"))

    # ------------------------------------------------------------------ main loop
    def run(self) -> int:
        self.register()
        signal.signal(signal.SIGTERM, lambda *_: self.shutdown())
        hb = threading.Thread(target=self._heartbeat_loop, daemon=True, name="uao-heartbeat")
        hb.start()
        while not self._stop.is_set():
            with self._lock:
                free = self.slots - len(self.leases)
            if self._draining:
                if self.exit_when_drained and not self.leases:
                    log.info("node drained; exiting")
                    break
                self._stop.wait(0.2)
                continue
            if free <= 0:
                self._stop.wait(0.05)
                continue
            if not self._try_claim(free):
                self._stop.wait(0.1)
        self._pool.shutdown(wait=True)
        return 0

    def _try_claim(self, free: int) -> bool:
        try:
            items = self.client.call("POST", f"/v1/nodes/{self.node_id}/claim", {"max": free})
        except Unreachable:
            return False
        self.last_contact = time.monotonic()
        for item in items:
            lease = Lease(item=item, token=item["lease_token"])
            with self._lock:
                self.leases[lease.dispatch_id] = lease
            self._pool.submit(self._execute_safe, lease)
        return bool(items)

    def shutdown(self) -> None:
        log.info("shutdown requested: draining in-flight work")
        self._draining = True
        self.exit_when_drained = True

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                leases = [{"dispatch_id": l.dispatch_id, "lease_token": l.token} for l in self.leases.values()]
            try:
                res = self.client.call("POST", f"/v1/nodes/{self.node_id}/heartbeat",
                                       {"leases": leases, "stats": {"inflight": len(leases)}})
                mono = time.monotonic()
                self.last_contact = mono
                self.lease_ttl = float(res.get("lease_ttl", self.lease_ttl))
                with self._lock:
                    for lease in self.leases.values():
                        if lease.dispatch_id in res.get("revoked", []):
                            lease.revoked = True
                        elif any(x["dispatch_id"] == lease.dispatch_id for x in leases):
                            lease.last_ok = mono
                        if lease.dispatch_id in res.get("cancel", []):
                            lease.cancel = True
                if res.get("status") == "DRAINING":
                    self._draining = True
                if self.spool.size():
                    self.spool.flush(self.client)
            except Unreachable:
                pass
            except RuntimeError as exc:
                log.error("heartbeat rejected: %s", exc)
                if "deregistered" in str(exc):
                    self._stop.set()
            self._stop.wait(max(0.2, self.lease_ttl / 3))

    # ------------------------------------------------------------------ execution
    def _should_stop(self, lease: Lease) -> bool:
        if lease.revoked or lease.cancel:
            return True
        silent = time.monotonic() - lease.last_ok
        if lease.item.get("offline_policy") == "store_and_forward":
            return silent > self.lease_ttl + float(lease.item.get("offline_grace") or 0)
        return silent > self.lease_ttl * 0.6

    def _execute_safe(self, lease: Lease) -> None:
        try:
            self._execute(lease)
        except Exception:  # pragma: no cover - defensive: never kill the worker thread pool
            log.exception("task execution crashed")
        finally:
            with self._lock:
                self.leases.pop(lease.dispatch_id, None)

    def _send(self, lease: Lease, path: str, body: dict, *, final: bool) -> bool:
        deadline = time.monotonic() + (self.lease_ttl if final else 1.0)
        while True:
            try:
                self.client.call("POST", path, body)
                return True
            except Unreachable:
                if lease.item.get("offline_policy") == "store_and_forward":
                    self.spool.put(path, body)
                    return False
                if time.monotonic() > deadline:
                    log.warning("could not deliver report for %s; control plane will reclaim", lease.dispatch_id)
                    return False
                time.sleep(0.2)

    def _report(self, lease: Lease, kind: str, payload: dict, *, report_id: str | None = None) -> None:
        body = {"dispatch_id": lease.dispatch_id, "lease_token": lease.token, "kind": kind, "payload": payload,
                "report_id": report_id or new_id("rep")}
        self._send(lease, f"/v1/nodes/{self.node_id}/reports", body, final=kind != "checkpoint")

    def _effect(self, lease: Lease, action: str, body: dict) -> dict:
        body = {"dispatch_id": lease.dispatch_id, "lease_token": lease.token, **body}
        return self.client.call("POST", f"/v1/nodes/{self.node_id}/effects-{action}", body)

    def _report_output_invalid(self, lease: Lease, errors: list[str], final_id: str, *, started: float | None = None,
                               span_id: str | None = None, item: dict | None = None) -> None:
        body: dict[str, Any] = {"error": {"code": ErrorCategory.OUTPUT_INVALID.value,
                                          "message": "output does not match declared schema",
                                          "retryable": False, "detail": {"errors": errors[:50]}},
                                "effect_unknown": False}
        if span_id and item is not None:
            body["spans"] = [{"span_id": span_id, "name": f"invoke {item['capability_id']}.{item['operation']}",
                              "start": started, "end": time.time(), "status": "ERROR",
                              "attributes": {"uao.node_id": self.node_id,
                                             "error": ErrorCategory.OUTPUT_INVALID.value}}]
        self._report(lease, "failure", body, report_id=final_id)

    def _maybe_fault(self, point: str, item: dict) -> None:
        if not self.fault:
            return
        name, _, target = self.fault.partition(":")
        if name == point and (not target or target in (item.get("capability_id"), item.get("step_id"))):
            log.error("fault injection: exiting at %s", point)
            os._exit(137)

    def _execute(self, lease: Lease) -> None:
        item = lease.item
        final_id = f"{lease.dispatch_id}:final"
        started = time.time()
        span_id = new_span_id()
        try:
            manifest = CapabilityManifest.model_validate(item["manifest"])
        except Exception as exc:
            self._report(lease, "failure", {"error": {"code": "CONNECTOR_UNAVAILABLE", "message": str(exc)[:300],
                                                       "retryable": False}}, report_id=final_id)
            return
        payload = item.get("input") or {}
        # UAO-P06-111: enforce the declared input_schema before the connector is created, before the effect ledger
        # is opened and before the connector is invoked, so a wrong input fails with INVALID_INPUT and no external
        # effect can happen (as in delegation.py; PR #53 review LOW-1).
        try:
            check_operation_input(manifest, item["operation"], payload)
        except UAOError as exc:
            self._report(lease, "failure", {"error": {"code": exc.category.value, "message": exc.message[:300],
                                                       "retryable": False, "detail": exc.detail},
                                            "effect_unknown": False}, report_id=final_id)
            return
        try:
            connector = self.connectors.create(manifest)
        except Exception as exc:
            self._report(lease, "failure", {"error": {"code": "CONNECTOR_UNAVAILABLE", "message": str(exc)[:300],
                                                       "retryable": False}}, report_id=final_id)
            return
        non_idempotent = not item.get("idempotent") and item.get("kind") == "execute"
        if non_idempotent:
            try:
                decision = self._effect(lease, "begin", {"request_digest": ""})
            except (Unreachable, RuntimeError):
                return  # cannot safely start a side effect without the ledger: let the lease lapse
            if decision["decision"] == "already_applied":
                # UAO-P06-111: a result replayed from the ledger is held to the same output contract
                errors = check_operation_output(manifest, item["operation"], decision.get("result"))
                if errors:
                    self._report_output_invalid(lease, errors, final_id)
                    return
                self._report(lease, "result", {"output": decision.get("result"), "from_ledger": True},
                             report_id=final_id)
                return
            if decision["decision"] != "proceed":
                log.warning("effect begin refused (%s) for %s", decision["decision"], lease.dispatch_id)
                return
            self._maybe_fault("crash_after_begin", item)

        def on_checkpoint(cp: dict) -> None:
            self._report(lease, "checkpoint", {"checkpoint": cp})
            self._maybe_fault("crash_after_checkpoint", item)

        ctx = InvocationContext(
            task_id=item["task_id"], workflow_id=item["workflow_id"],
            trace_id=item.get("traceparent", "00-" + "0" * 32 + "-").split("-")[1], tenant_id=item["tenant_id"],
            actor=f"node:{self.node_id}", idempotency_key=item["idempotency_key"],
            timeout_seconds=int(item.get("timeout_seconds") or 30),
            metadata={"checkpoint": item.get("checkpoint"), "on_checkpoint": on_checkpoint,
                      "should_stop": lambda: self._should_stop(lease), "traceparent": item.get("traceparent", ""),
                      "approval_id": item.get("approval_id"), "approval_grant": item.get("approval_grant"),
                      "resources": item.get("resources") or {}},
        )
        try:
            envelope = connector.invoke(item["operation"], payload, ctx)
            self._maybe_fault("crash_after_effect", item)
            if envelope.status != "succeeded":
                raise ConnectorError(str((envelope.error or {}).get("message", envelope.status)),
                                     category=ErrorCategory.PERMANENT_FAILURE)
            output = envelope.output
            if non_idempotent:
                try:
                    self._effect(lease, "finish", {"outcome": "applied", "result": output})
                except (Unreachable, RuntimeError):
                    pass  # ledger stays PENDING -> reconcile path on the control plane
            # UAO-P06-111: apply the declared output_schema to every successful output, as delegation.py does.
            # The effect (if any) has happened and is recorded as applied above; the result is not accepted.
            errors = check_operation_output(manifest, item["operation"], output)
            if errors:
                self._report_output_invalid(lease, errors, final_id, started=started, span_id=span_id, item=item)
                return
            span = {"span_id": span_id, "name": f"invoke {item['capability_id']}.{item['operation']}",
                    "start": started, "end": time.time(), "status": "OK",
                    "attributes": {"uao.node_id": self.node_id, "uao.attempt": item.get("attempt")}}
            self._report(lease, "result", {"output": output, "usage": envelope.usage, "spans": [span]},
                         report_id=final_id)
            self.completed += 1
        except UAOError as exc:
            category = getattr(exc, "category", ErrorCategory.UNKNOWN)
            retryable = bool(getattr(exc, "retryable", False))
            effect_unknown = False
            if non_idempotent:
                if category in DEFINITELY_NOT_APPLIED:
                    try:
                        self._effect(lease, "finish", {"outcome": "absent"})
                    except (Unreachable, RuntimeError):
                        effect_unknown = True
                else:
                    effect_unknown = True
            span = {"span_id": span_id, "name": f"invoke {item['capability_id']}.{item['operation']}",
                    "start": started, "end": time.time(), "status": "ERROR",
                    "attributes": {"uao.node_id": self.node_id, "error": category.value}}
            self._report(lease, "failure", {"error": {"code": category.value, "message": exc.message[:300],
                                                       "retryable": retryable, "detail": exc.detail},
                                            "effect_unknown": effect_unknown, "spans": [span]}, report_id=final_id)
        except Exception as exc:  # unexpected connector bug: treat as unknown outcome
            self._report(lease, "failure", {"error": {"code": "UNKNOWN", "message": str(exc)[:300],
                                                       "retryable": True}, "effect_unknown": non_idempotent},
                         report_id=final_id)


def main_worker(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="uao worker")
    parser.add_argument("--server", action="append", default=[],
                        help="control-plane URL (repeat for fail-over across replicas)")
    parser.add_argument("--credential-file", required=True)
    parser.add_argument("--enrollment-token-file", default=None)
    parser.add_argument("--name", default=None)
    parser.add_argument("--slots", type=int, default=2)
    parser.add_argument("--label", action="append", default=[], help="key=value")
    parser.add_argument("--capability", action="append", default=[])
    parser.add_argument("--spool", default=None)
    parser.add_argument("--version", default="0.2.0")
    parser.add_argument("--exit-when-drained", action="store_true")
    parser.add_argument("--ca-bundle", default=None)
    parser.add_argument("--client-cert", default=os.environ.get("UAO_TLS_CLIENT_CERT"),
                        help="PEM client certificate for mTLS (ADR-0030)")
    parser.add_argument("--client-key", default=os.environ.get("UAO_TLS_CLIENT_KEY"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.environ.get("UAO_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # distributed workers always apply the SSRF egress guard to HTTP connectors (ADR-0020)
    os.environ.setdefault("UAO_EGRESS_ENFORCE", "1")
    # ...and run every process connector inside the bubblewrap sandbox, fail-closed (ADR-0021)
    os.environ.setdefault("UAO_PROCESS_SANDBOX", "1")
    servers = args.server or [s for s in os.environ.get("UAO_SERVERS", "").split(",") if s]
    token = None
    if args.enrollment_token_file:
        token = Path(args.enrollment_token_file).read_text().strip()
    labels = dict(x.split("=", 1) for x in args.label if "=" in x)
    worker = Worker(servers, credential_file=args.credential_file, enrollment_token=token, name=args.name,
                    slots=args.slots, labels=labels, capabilities=args.capability or None, spool_path=args.spool,
                    version=args.version, exit_when_drained=args.exit_when_drained,
                    verify=args.ca_bundle or True,
                    client_cert=(args.client_cert, args.client_key) if args.client_cert else None)
    return worker.run()
