"""UAO OT gateway: a separate, read-only-by-default bridge to the plant (ADR-0019).

Design rules (UAO-DOC-04 OT section, mandate A-8):

* runs as its **own process** (``uao ot-gateway``) with its own configuration, credentials and audit log; the
  control plane and workers never talk to the plant directly;
* **read-only by default** (``mode: read-only``); ``advisory-write`` must be enabled explicitly per gateway and
  then only for allowlisted *setpoint* tags with hard bounds, a maximum step, a per-tag rate limit and an
  approval reference on every request;
* every accepted write is first **dry-run on a digital twin** (a copy of the machine model) for
  ``twin_horizon_seconds``; if the twin predicts a trip the request is refused (``TWIN_REJECTED``);
* **safety tags are never writable** (E-stop, guards, interlocks) — the config loader rejects them, the request
  path rejects them again, and the plant's own interlocks refuse setpoints while tripped;
* **no real-time control, E-stop, start/stop, reset or bypass** commands exist; ``/ot/v1/command/*`` always returns
  ``403 NOT_SUPPORTED_BY_DESIGN``;
* the gateway holds **no OT secrets** in its config: client tokens are stored as SHA-256 hashes only;
* every request (allowed or denied) is appended to a hash-chained JSONL audit log;
* **approvals are verified independently** (ADR-0027): an advisory write needs a signed approval grant from
  the control plane (Ed25519, verified with the configured *public* keys only), bound to this exact tag, value,
  request id, site and validity window; a grant authorises one request only, also across gateway restarts
  (applied requests are rebuilt from the audit log).
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from ..security.approval_grant import GrantError, GrantVerifier, check_binding
from .plant import SAFETY_SUFFIXES, Plant, PlantConsole, PlantRunner

log = logging.getLogger("uao.ot.gateway")

MODES = ("read-only", "advisory-write")
MAX_BODY = 64 * 1024
FORBIDDEN_CONFIG_KEYS = ("bypass", "override_interlock", "disable_interlock", "estop_write", "allow_safety")


class ConfigError(ValueError):
    pass


def sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_safety_tag(tag: str) -> bool:
    last = tag.rsplit(".", 1)[-1].lower()
    return last in SAFETY_SUFFIXES or any(word in tag.lower() for word in ("estop", "e-stop", "interlock", "guard",
                                                                          "safety", "bypass"))


def _walk_keys(obj: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.append(str(k))
            keys.extend(_walk_keys(v))
    elif isinstance(obj, list):
        for v in obj:
            keys.extend(_walk_keys(v))
    return keys


def load_config(raw: dict) -> dict:
    """Validate a gateway configuration; raises :class:`ConfigError` listing every problem."""
    problems: list[str] = []
    for k in _walk_keys(raw):
        if any(word in k.lower() for word in FORBIDDEN_CONFIG_KEYS):
            problems.append(f"configuration key {k!r} is not supported (interlocks cannot be bypassed)")
        if k.lower() in ("token", "password", "secret", "api_key"):
            problems.append(f"plaintext credential key {k!r} is not allowed; store token_sha256 only")
    mode = raw.get("mode", "read-only")
    if mode not in MODES:
        problems.append(f"mode must be one of {MODES}")
    clients = raw.get("clients") or []
    if not clients:
        problems.append("at least one client (name, token_sha256, scopes) is required")
    for c in clients:
        h = str(c.get("token_sha256", ""))
        if len(h) != 64 or any(ch not in "0123456789abcdef" for ch in h):
            problems.append(f"client {c.get('name')!r}: token_sha256 must be 64 lowercase hex chars")
        bad = set(c.get("scopes") or []) - {"read", "write", "audit"}
        if bad:
            problems.append(f"client {c.get('name')!r}: unknown scopes {sorted(bad)}")
    writes = raw.get("write_allowlist") or []
    if writes and mode == "read-only":
        problems.append("write_allowlist given but mode is read-only (set mode: advisory-write explicitly)")
    for w in writes:
        tag = str(w.get("tag", ""))
        if is_safety_tag(tag):
            problems.append(f"safety tag {tag!r} can never be writable")
        if "*" in tag or "?" in tag:
            problems.append(f"write allowlist entries must be exact tags, got {tag!r}")
        if not tag.endswith("setpoint"):
            problems.append(f"only setpoint tags may be written (advisory), got {tag!r}")
        if not isinstance(w.get("min"), (int, float)) or not isinstance(w.get("max"), (int, float)):
            problems.append(f"write tag {tag!r} needs numeric min and max bounds")
        elif w["min"] > w["max"]:
            problems.append(f"write tag {tag!r}: min > max")
    if float(raw.get("min_write_interval_seconds", 5)) < 1:
        problems.append("min_write_interval_seconds must be >= 1 (the gateway is not a real-time controller)")
    if float(raw.get("twin_horizon_seconds", 300)) < 30:
        problems.append("twin_horizon_seconds must be >= 30 (digital-twin dry run is mandatory)")
    if not raw.get("read_allowlist"):
        problems.append("read_allowlist is required (deny by default)")
    keys = raw.get("approval_public_keys") or {}
    if mode == "advisory-write" and not keys:
        problems.append("advisory-write needs approval_public_keys (kid -> Ed25519 public key) to verify approvals")
    if keys:
        try:
            GrantVerifier(dict(keys), max_ttl=float(raw.get("approval_max_ttl_seconds", 3600)),
                          clock_skew=float(raw.get("approval_clock_skew_seconds", 30)))
        except (ValueError, TypeError) as exc:
            problems.append(f"approval_public_keys: {exc}")
    if float(raw.get("approval_max_ttl_seconds", 3600)) > 86400:
        problems.append("approval_max_ttl_seconds must be <= 86400")
    if not 0 <= float(raw.get("approval_clock_skew_seconds", 30)) <= 300:
        problems.append("approval_clock_skew_seconds must be within [0, 300]")
    if problems:
        raise ConfigError("; ".join(problems))
    cfg = dict(raw)
    cfg.setdefault("gateway_id", "ot-gateway")
    cfg["mode"] = mode
    cfg["min_write_interval_seconds"] = float(raw.get("min_write_interval_seconds", 5))
    cfg["max_reads_per_minute"] = int(raw.get("max_reads_per_minute", 600))
    cfg["twin_horizon_seconds"] = float(raw.get("twin_horizon_seconds", 300))
    cfg["write_allowlist"] = {w["tag"]: w for w in writes}
    return cfg


class AuditLog:
    """Append-only, hash-chained JSONL audit log owned by the gateway."""

    def __init__(self, path: str | None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.records: list[dict] = []
        self.head = "0" * 64
        if self.path and self.path.exists():
            for line in self.path.read_text().splitlines():
                rec = json.loads(line)
                self.records.append(rec)
                self.head = rec["hash"]

    def append(self, entry: dict) -> dict:
        with self._lock:
            rec = {"seq": len(self.records) + 1, "at": time.time(), **entry, "prev_hash": self.head}
            body = json.dumps(rec, sort_keys=True, default=str)
            rec["hash"] = hashlib.sha256((self.head + "|" + body).encode()).hexdigest()
            self.head = rec["hash"]
            self.records.append(rec)
            if self.path:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            return rec

    def verify(self) -> dict:
        prev = "0" * 64
        for rec in self.records:
            body = {k: v for k, v in rec.items() if k != "hash"}
            if body.get("prev_hash") != prev:
                return {"ok": False, "broken_at": rec["seq"]}
            digest = hashlib.sha256((prev + "|" + json.dumps(body, sort_keys=True, default=str)).encode()).hexdigest()
            if digest != rec["hash"]:
                return {"ok": False, "broken_at": rec["seq"]}
            prev = rec["hash"]
        return {"ok": True, "records": len(self.records), "head": prev}


class Denied(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Gateway:
    def __init__(self, config: dict, plant: Plant) -> None:
        self.cfg = load_config(config)
        self.plant = plant
        self.audit = AuditLog(self.cfg.get("audit_path"))
        self._clients = {c["token_sha256"]: c for c in self.cfg["clients"]}
        self._last_write: dict[str, float] = {}
        self._reads: dict[str, list[float]] = {}
        self._writes: dict[str, dict] = {}
        self._approvals_used: dict[str, str] = {}          # approval_id -> request_id (one request per approval)
        self._lock = threading.Lock()
        self._verifier = None
        if self.cfg.get("approval_public_keys"):
            self._verifier = GrantVerifier(dict(self.cfg["approval_public_keys"]),
                                           max_ttl=float(self.cfg.get("approval_max_ttl_seconds", 3600)),
                                           clock_skew=float(self.cfg.get("approval_clock_skew_seconds", 30)))
        # Durable idempotency: writes applied before a restart are known from the audit log, so a replayed
        # request (or grant) never reaches the plant twice.
        for rec in self.audit.records:
            if rec.get("action") == "POST /ot/v1/write" and rec.get("outcome") == "allowed":
                d = rec.get("detail") or {}
                rid = str(d.get("request_id") or "")
                if rid:
                    self._writes.setdefault(rid, {"accepted": True, "tag": d.get("tag"), "requested": d.get("value"),
                                                  "request_id": rid, "approval_ref": d.get("approval_ref"),
                                                  "at": rec.get("at"), "restored_from_audit": True})
                    if d.get("approval_ref"):
                        self._approvals_used.setdefault(str(d["approval_ref"]), rid)

    # ------------------------------------------------------------------ auth & policy
    def authenticate(self, header: str | None) -> dict:
        if not header or not header.lower().startswith("bearer "):
            raise Denied(401, "UNAUTHENTICATED", "bearer token required")
        digest = sha256_hex(header[7:].strip())
        for known, client in self._clients.items():
            if hmac.compare_digest(known, digest):
                return client
        raise Denied(401, "UNAUTHENTICATED", "unknown client")

    @staticmethod
    def _need(client: dict, scope: str) -> None:
        if scope not in (client.get("scopes") or []):
            raise Denied(403, "SCOPE_REQUIRED", f"scope {scope!r} required")

    def readable(self, tag: str) -> bool:
        return any(fnmatch.fnmatchcase(tag, pat) for pat in self.cfg["read_allowlist"])

    # ------------------------------------------------------------------ operations
    def tags(self, client: dict) -> list[dict]:
        self._need(client, "read")
        out = []
        for tag, meta in sorted(self.plant.tag_catalog().items()):
            if self.readable(tag):
                out.append({"tag": tag, **meta, "writable": tag in self.cfg["write_allowlist"]
                            and self.cfg["mode"] == "advisory-write"})
        return out

    def read(self, client: dict, tags: list[str]) -> dict:
        self._need(client, "read")
        if not isinstance(tags, list) or not tags or len(tags) > 200:
            raise Denied(400, "BAD_REQUEST", "tags must be a non-empty list (max 200)")
        denied = [t for t in tags if not isinstance(t, str) or not self.readable(t)]
        if denied:
            raise Denied(403, "NOT_ALLOWLISTED", f"tags not in read allowlist: {denied[:10]}")
        now = time.time()
        with self._lock:
            window = [x for x in self._reads.get(client["name"], []) if x > now - 60] + [now]
            self._reads[client["name"]] = window
        if len(window) > self.cfg["max_reads_per_minute"]:
            raise Denied(429, "RATE_LIMITED", "read rate limit exceeded")
        values = {}
        for t in tags:
            try:
                values[t] = {"value": self.plant.read(t), "quality": "good", "ts": now}
            except KeyError:
                values[t] = {"value": None, "quality": "bad_unknown_tag", "ts": now}
        return {"gateway_id": self.cfg["gateway_id"], "site": self.cfg.get("site"), "values": values,
                "provenance": {"source": f"ot:{self.cfg['gateway_id']}", "trust": "internal", "observed_at": now}}

    def write(self, client: dict, body: dict) -> dict:
        self._need(client, "write")
        tag, value = body.get("tag"), body.get("value")
        request_id = str(body.get("request_id") or "")
        if not request_id or len(request_id) > 200:
            raise Denied(400, "BAD_REQUEST", "request_id (idempotency key) required")
        with self._lock:
            if request_id in self._writes:
                return {**self._writes[request_id], "replayed": True}
        if not isinstance(tag, str):
            raise Denied(400, "BAD_REQUEST", "tag required")
        if is_safety_tag(tag):
            raise Denied(403, "SAFETY_TAG_NEVER_WRITABLE", "safety/interlock tags cannot be written through UAO")
        if self.cfg["mode"] != "advisory-write":
            raise Denied(403, "READ_ONLY", "gateway is read-only")
        rule = self.cfg["write_allowlist"].get(tag)
        if rule is None:
            raise Denied(403, "NOT_ALLOWLISTED", f"tag {tag!r} is not in the write allowlist")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise Denied(422, "BAD_VALUE", "numeric value required")
        if not (rule["min"] <= value <= rule["max"]):
            raise Denied(422, "OUT_OF_BOUNDS", f"value must be within [{rule['min']}, {rule['max']}]")
        current = self.plant.read(tag)
        max_step = rule.get("max_step")
        if max_step is not None and abs(float(value) - float(current)) > float(max_step):
            raise Denied(422, "STEP_TOO_LARGE", f"change larger than max_step {max_step}")
        approval = self._verify_approval(body, tag, value, request_id)
        now = time.time()
        with self._lock:
            used = self._approvals_used.get(approval)
            if used is not None and used != request_id:
                raise Denied(403, "APPROVAL_REUSED", "this approval already authorised another request")
            last = self._last_write.get(tag, 0.0)
            if now - last < self.cfg["min_write_interval_seconds"]:
                raise Denied(429, "RATE_LIMITED", "per-tag write interval not elapsed")
            self._last_write[tag] = now
        # digital-twin dry run with the same parameters before anything reaches the plant (ADR-0011)
        twin_ok, twin_reason, peak = self.plant.predict_setpoint(tag, float(value),
                                                                 horizon=self.cfg["twin_horizon_seconds"])
        if not twin_ok:
            raise Denied(409, "TWIN_REJECTED", f"{twin_reason} (peak temperature {peak})")
        ok, reason, applied = self.plant.request_setpoint(tag, float(value))
        if not ok:
            raise Denied(409, "PLANT_REFUSED", reason)
        result = {"accepted": True, "tag": tag, "requested": value, "applied_value": applied, "plant": reason,
                  "twin": {"horizon_seconds": self.cfg["twin_horizon_seconds"], "peak_temperature": peak},
                  "request_id": request_id, "approval_ref": approval, "at": now}
        with self._lock:
            self._writes[request_id] = result
            self._approvals_used[approval] = request_id
        return result

    def _verify_approval(self, body: dict, tag: str, value: Any, request_id: str) -> str:
        """Return the verified approval id or raise :class:`Denied` (ADR-0027)."""
        grant = body.get("approval_grant")
        if not grant and not body.get("approval_ref"):
            raise Denied(403, "APPROVAL_REQUIRED", "advisory writes need a signed approval grant")
        if self._verifier is None:      # cannot happen for a validated advisory-write config; fail closed anyway
            raise Denied(403, "APPROVAL_UNVERIFIABLE", "no approval public keys configured")
        try:
            claims = self._verifier.verify(grant)
            expected: dict[str, Any] = {"operation": "write_setpoint", "request_id": request_id,
                                        "input": {"tag": tag, "value": value}}
            if self.cfg.get("site"):
                expected["site"] = self.cfg["site"]
            check_binding(claims, expected)
        except GrantError as exc:
            raise Denied(403, exc.code, exc.message) from exc
        ref = body.get("approval_ref")
        if ref and str(ref) != claims["approval_id"]:
            raise Denied(403, "APPROVAL_MISMATCH", "approval_ref differs from the signed grant")
        return str(claims["approval_id"])

    def write_status(self, client: dict, request_id: str) -> dict:
        self._need(client, "read")
        with self._lock:
            res = self._writes.get(request_id)
        return {"applied": res is not None, "result": res}


class _Handler(BaseHTTPRequestHandler):
    gateway: Gateway

    def log_message(self, fmt: str, *args: Any) -> None:  # route to logging
        log.debug(fmt, *args)

    def _send(self, status: int, payload: Any) -> None:
        data = json.dumps(payload, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise Denied(413, "TOO_LARGE", "request body too large")
        if n == 0:
            return {}
        try:
            body = json.loads(self.rfile.read(n))
        except ValueError as exc:
            raise Denied(400, "BAD_REQUEST", "invalid JSON") from exc
        if not isinstance(body, dict):
            raise Denied(400, "BAD_REQUEST", "JSON object required")
        return body

    def _handle(self, method: str) -> None:
        gw = self.gateway
        path = urlsplit(self.path).path
        client_name, action, detail = None, f"{method} {path}", {}
        try:
            if method == "GET" and path == "/ot/v1/health":
                return self._send(200, {"status": "ok", "gateway_id": gw.cfg["gateway_id"], "mode": gw.cfg["mode"],
                                        "site": gw.cfg.get("site")})
            client = gw.authenticate(self.headers.get("Authorization"))
            client_name = client["name"]
            if path.startswith("/ot/v1/command"):
                body = self._body() if method == "POST" else {}
                detail = {"command": path.rsplit("/", 1)[-1], "body_keys": sorted(body)}
                raise Denied(403, "NOT_SUPPORTED_BY_DESIGN",
                             "E-stop, start/stop, reset, interlock bypass and real-time control are not exposed")
            if method == "GET" and path == "/ot/v1/tags":
                result = gw.tags(client)
            elif method == "POST" and path == "/ot/v1/read":
                body = self._body()
                detail = {"tags": body.get("tags")}
                result = gw.read(client, body.get("tags"))
            elif method == "POST" and path == "/ot/v1/write":
                body = self._body()
                detail = {k: body.get(k) for k in ("tag", "value", "request_id", "approval_ref", "reason")}
                if body.get("approval_grant"):
                    detail["approval_grant_sha256"] = hashlib.sha256(str(body["approval_grant"]).encode()).hexdigest()
                result = gw.write(client, body)
                detail["approval_ref"] = result.get("approval_ref")
            elif method == "GET" and path.startswith("/ot/v1/writes/"):
                result = gw.write_status(client, unquote(path.rsplit("/", 1)[-1]))
            elif method == "GET" and path == "/ot/v1/audit":
                gw._need(client, "audit")
                return self._send(200, {"verify": gw.audit.verify(), "records": gw.audit.records[-500:]})
            else:
                raise Denied(404, "NOT_FOUND", "unknown endpoint")
            gw.audit.append({"client": client_name, "action": action, "outcome": "allowed", "detail": detail})
            return self._send(200, result)
        except Denied as exc:
            gw.audit.append({"client": client_name, "action": action, "outcome": "denied", "code": exc.code,
                             "detail": detail})
            return self._send(exc.status, {"error": {"code": exc.code, "message": exc.message}})

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")


def serve(gateway: Gateway, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    handler = type("GatewayHandler", (_Handler,), {"gateway": gateway})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="ot-gateway", daemon=True).start()
    return server


class _ConsoleHandler(BaseHTTPRequestHandler):
    """Simulation-only shop-floor console (separate port + token); models physical actions."""

    console: PlantConsole
    token_sha256: str

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug(fmt, *args)

    def do_POST(self) -> None:  # noqa: N802
        auth = self.headers.get("Authorization") or ""
        if not auth.lower().startswith("bearer ") or not hmac.compare_digest(sha256_hex(auth[7:].strip()),
                                                                              self.token_sha256):
            self.send_response(401)
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n <= MAX_BODY else {}
        action = urlsplit(self.path).path.rsplit("/", 1)[-1]
        fn = {"press_estop": self.console.press_estop, "release_estop": self.console.release_estop,
              "open_guard": self.console.open_guard, "close_guard": self.console.close_guard,
              "local_reset": self.console.local_reset,
              "wear_bearing": lambda m: self.console.wear_bearing(m, body.get("heat_bias", 0))}.get(action)
        if fn is None or body.get("machine") not in self.console.plant.machines:
            self.send_response(404)
            self.end_headers()
            return
        res = fn(body["machine"])
        data = json.dumps({"ok": res is not False}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve_console(console: PlantConsole, token_sha256: str, host: str = "127.0.0.1",
                  port: int = 0) -> ThreadingHTTPServer:
    handler = type("ConsoleHandler", (_ConsoleHandler,), {"console": console, "token_sha256": token_sha256})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="plant-console", daemon=True).start()
    return server


def main_gateway(argv: list[str] | None = None) -> int:
    import argparse

    import yaml

    parser = argparse.ArgumentParser(prog="uao ot-gateway", description="separate read-only-by-default OT gateway")
    parser.add_argument("--config", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8200)
    parser.add_argument("--check-config", action="store_true", help="validate the configuration and exit")
    parser.add_argument("--console-port", type=int, default=None,
                        help="simulation only: expose the shop-floor console on this loopback port")
    parser.add_argument("--speedup", type=float, default=1.0, help="simulation time factor")
    parser.add_argument("--port-file", default=None, help="write the bound port here (for tests)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.environ.get("UAO_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    raw = yaml.safe_load(Path(args.config).read_text())
    try:
        cfg = load_config(raw)
    except ConfigError as exc:
        print(f"invalid gateway configuration: {exc}")
        return 2
    if args.check_config:
        print(json.dumps({"ok": True, "gateway_id": cfg["gateway_id"], "mode": cfg["mode"],
                          "write_tags": sorted(cfg["write_allowlist"])}))
        return 0
    backend = raw.get("backend") or {}
    if backend.get("type", "simulator") != "simulator":
        print("only the 'simulator' backend is implemented; real fieldbus drivers are out of scope (ADR-0019)")
        return 2
    plant = Plant(backend.get("lines") or {"L1": ["M1", "M2"]})
    runner = PlantRunner(plant, speedup=args.speedup)
    runner.start()
    gw = Gateway(raw, plant)
    server = serve(gw, args.host, args.port)
    if args.console_port is not None:
        token_hash = os.environ.get("UAO_OT_CONSOLE_TOKEN_SHA256", "")
        if len(token_hash) != 64:
            print("--console-port needs UAO_OT_CONSOLE_TOKEN_SHA256")
            return 2
        console = serve_console(PlantConsole(plant), token_hash, "127.0.0.1", args.console_port)
        log.warning("SIMULATION console on 127.0.0.1:%s", console.server_address[1])
    if args.port_file:
        Path(args.port_file).write_text(str(server.server_address[1]))
    log.info("OT gateway %s listening on %s:%s mode=%s", cfg["gateway_id"], args.host, server.server_address[1],
             cfg["mode"])
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        runner.stop()
    return 0
