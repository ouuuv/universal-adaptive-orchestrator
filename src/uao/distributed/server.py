"""HTTP API of a control-plane replica (``/v1``) — ADR-0007.

Run several replicas against the same PostgreSQL database; each embeds a
:class:`~uao.distributed.coordinator.Coordinator` that competes for partition
leases. Any replica can serve any request: API handlers only append intents or
perform compare-and-set operations, decisions are taken by partition owners.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from ..store import SqlStore
from ..store.sqlite_fence import fence_from_env
from .audit import Anchorer, read_anchors, verify_chain, verify_with_anchors
from .common import DistError, Forbidden, NotFound, Principal, parse_traceparent
from .control import ControlPlane, RuntimeConfig
from .coordinator import Coordinator
from .outbox import OutboxPublisher

log = logging.getLogger("uao.server")
WEB = Path(__file__).resolve().parent.parent / "web"


class Replica:
    def __init__(self, store_url: str, *, config: RuntimeConfig | None = None, replica_id: str | None = None,
                 run_coordinator: bool = True, publisher: OutboxPublisher | None = None,
                 bootstrap_token_file: str | None = None) -> None:
        self.config = config or RuntimeConfig.from_env()
        self.store = SqlStore(store_url)
        self.control = ControlPlane(self.store, self.config)
        self.replica_id = replica_id or os.environ.get("UAO_REPLICA_ID") or \
            f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.run_coordinator = run_coordinator
        self.coordinator = Coordinator(self.store, self.config, self.replica_id,
                                       publisher=publisher or OutboxPublisher.from_env())
        self.bootstrap_token_file = bootstrap_token_file or os.environ.get("UAO_BOOTSTRAP_TOKEN_FILE")
        self._lock = threading.Lock()
        self.started = False
        self.anchorer = Anchorer.from_env(self.store, self.replica_id)
        self.fence = None  # SQLite only: terminates a frozen peer that holds the write lock (ADR-0024)

    def start(self) -> None:
        with self._lock:
            if self.started:
                return
            self.fence = fence_from_env(self.store, partition_ttl=self.config.partition_ttl,
                                        label={"replica_id": self.replica_id})
            self.control.bootstrap()
            created = self.control.bootstrap_admin()
            if created and self.bootstrap_token_file:
                path = Path(self.bootstrap_token_file)
                path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(created[1])
                log.warning("bootstrap admin token written to %s", path)
            elif created:
                log.warning("bootstrap admin created but no UAO_BOOTSTRAP_TOKEN_FILE set; token discarded")
            if self.run_coordinator:
                self.coordinator.start()
            if self.anchorer is not None:
                self.anchorer.start()
            self.started = True

    def stop(self) -> None:
        if self.run_coordinator:
            self.coordinator.stop()
        if self.anchorer is not None:
            self.anchorer.stop()
        if self.fence is not None:
            self.fence.stop()
            self.fence = None
        self.store.close()
        self.started = False


MONITOR_ROUTES = frozenset({"/v1/metrics", "/v1/cluster", "/v1/whoami"})


def create_app(replica: Replica) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        replica.start()
        yield
        replica.stop()

    app = FastAPI(title="UAO control plane", version="0.2.0", lifespan=lifespan)
    cp = replica.control

    @app.exception_handler(DistError)
    async def _dist_error(request: Request, exc: DistError) -> JSONResponse:
        headers = {"Retry-After": "1"} if exc.status == 429 else None
        return JSONResponse(status_code=exc.status, headers=headers,
                            content={"error": {"code": exc.code, "message": exc.message, "detail": exc.detail}})

    def _peer(request: Request) -> str | None:
        # socket peer only; X-Forwarded-For and similar headers are deliberately ignored (ADR-0028)
        return request.client.host if request.client else None

    def _cert(request: Request) -> str | None:
        # TLS layer only (ADR-0030): set by PeerCertH11Protocol, never read from headers
        from ..security.workload_identity import peer_fingerprint

        return peer_fingerprint(request.scope)

    def principal(request: Request, authorization: str | None = Header(default=None)) -> Principal:
        token = None
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        p = cp.authenticate(token, client_ip=_peer(request), client_cert=_cert(request))
        # A credential holding only the "monitor" role reaches the observability routes and nothing else
        # (ADR-0032). Checked on the matched route template, so path variants cannot slip past, and
        # fail-closed for every route added later.
        if p.roles and p.roles <= {"monitor"}:
            route = getattr(request.scope.get("route"), "path", None)
            if route not in MONITOR_ROUTES:
                raise Forbidden("monitor credentials may only read /v1/metrics, /v1/cluster and /v1/whoami")
        return p

    # ------------------------------------------------------------------ health
    @app.get("/v1/health")
    def health() -> dict:
        return {"status": "ok", "replica_id": replica.replica_id}

    @app.get("/v1/ready")
    def ready() -> JSONResponse:
        ok = replica.store.ping()
        return JSONResponse(status_code=200 if ok else 503,
                            content={"ready": ok, "replica_id": replica.replica_id,
                                     "owned_partitions": sorted(replica.coordinator.owned)})

    @app.get("/v1/cluster")
    def cluster(p: Principal = Depends(principal)) -> dict:
        cp.require_platform_observer(p)   # replicas, partitions and the queue span every tenant (ADR-0032)
        data = cp.cluster()
        data["this_replica"] = {"replica_id": replica.replica_id, "owned": sorted(replica.coordinator.owned),
                                "stats": replica.coordinator.stats}
        return data

    @app.get("/v1/metrics")
    def metrics(p: Principal = Depends(principal)) -> PlainTextResponse:
        from .metrics import render_metrics

        scope = cp.observability_scope(p)   # installation-wide only for platform observers (ADR-0032)
        return PlainTextResponse(render_metrics(replica, scope), media_type="text/plain; version=0.0.4")

    @app.get("/v1/whoami")
    def whoami(p: Principal = Depends(principal)) -> dict:
        return {"principal_id": p.principal_id, "tenant_id": p.tenant_id, "kind": p.kind, "roles": sorted(p.roles)}

    # ------------------------------------------------------------------ admin
    @app.post("/v1/admin/tenants")
    def create_tenant(body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.create_tenant(p, str(body.get("tenant_id", "")), str(body.get("name", "")), body.get("quotas"))

    @app.get("/v1/admin/tenants")
    def list_tenants(p: Principal = Depends(principal)) -> list[dict]:
        return cp.list_tenants(p)

    @app.get("/v1/admin/tenants/{tenant_id}/usage")
    def tenant_usage(tenant_id: str, p: Principal = Depends(principal)) -> dict:
        return cp.tenant_usage(p, tenant_id)

    @app.put("/v1/admin/tenants/{tenant_id}/quotas")
    def set_quotas(tenant_id: str, body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.set_quotas(p, tenant_id, body)

    @app.post("/v1/admin/principals")
    def create_principal(body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.create_principal(p, tenant_id=str(body.get("tenant_id") or p.tenant_id),
                                   name=str(body.get("name", "user")), roles=list(body.get("roles") or []),
                                   kind=str(body.get("kind", "user")), attrs=body.get("attrs"))

    @app.post("/v1/admin/principals/{principal_id}/revoke")
    def revoke_principal(principal_id: str, p: Principal = Depends(principal)) -> dict:
        cp.revoke_principal(p, principal_id)
        return {"revoked": True}

    @app.post("/v1/admin/enrollment-tokens")
    def enrollment(body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.create_enrollment_token(p, pool=str(body.get("pool", "default")), site=str(body.get("site", "*")),
                                          trust=str(body.get("trust", "standard")), labels=body.get("labels"),
                                          tenant_id=body.get("tenant_id"), ttl=body.get("ttl"))

    @app.get("/v1/audit/verify")
    def audit_verify(p: Principal = Depends(principal)) -> dict:
        if not p.has("admin", "auditor"):
            raise Forbidden("forbidden")
        if replica.anchorer is not None:
            return verify_with_anchors(replica.store, read_anchors(replica.anchorer.path), replica.anchorer.key)
        return verify_chain(replica.store)

    @app.get("/v1/audit")
    def audit_list(after: int = 0, p: Principal = Depends(principal)) -> list[dict]:
        if not p.has("admin", "auditor"):
            raise Forbidden("forbidden")
        rows = replica.store.query("SELECT * FROM uao_audit_chain WHERE seq>? ORDER BY seq LIMIT 500", (after,))
        return cp.visible_audit_rows(p, [r for r in rows if p.tenant_id == "*" or r["tenant_id"] == p.tenant_id])

    @app.get("/v1/dlq")
    def dlq(p: Principal = Depends(principal)) -> list[dict]:
        return cp.dead_letters(p)

    @app.post("/v1/dlq/{dl_id}/replay")
    def dlq_replay(dl_id: int, p: Principal = Depends(principal)) -> dict:
        return cp.replay_dead_letter(p, dl_id)

    # ------------------------------------------------------------------ capabilities
    @app.get("/v1/capabilities")
    def capabilities(p: Principal = Depends(principal)) -> list[dict]:
        return cp.list_capabilities(p)

    @app.post("/v1/capabilities")
    def register_capability(body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.register_capability(p, body.get("manifest") or {}, tenant_id=body.get("tenant_id"))

    @app.post("/v1/capabilities/{capability_id}/transition")
    def transition(capability_id: str, body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.transition_capability(p, capability_id, str(body.get("target")), note=str(body.get("note", "")))

    # ------------------------------------------------------------------ workflows
    @app.post("/v1/workflows")
    def submit(body: dict = Body(...), p: Principal = Depends(principal),
               traceparent: str | None = Header(default=None)) -> dict:
        body = dict(body)
        body.pop("_traceparent", None)
        tp = parse_traceparent(traceparent)
        if tp:
            body["_traceparent"] = tp
        return cp.submit_workflow(p, body)

    @app.get("/v1/workflows")
    def list_workflows(status: str | None = None, limit: int = 100, p: Principal = Depends(principal)) -> list[dict]:
        return cp.list_workflows(p, status=status, limit=limit)

    @app.get("/v1/workflows/{workflow_id}")
    def get_workflow(workflow_id: str, p: Principal = Depends(principal)) -> dict:
        return cp.get_workflow(p, workflow_id)

    @app.post("/v1/workflows/{workflow_id}/commands")
    def command(workflow_id: str, body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.command(p, workflow_id, str(body.get("kind")), body.get("payload"))

    @app.get("/v1/workflows/{workflow_id}/events")
    def events(workflow_id: str, after: int = 0, p: Principal = Depends(principal)) -> list[dict]:
        return cp.events(p, workflow_id, after)

    @app.get("/v1/workflows/{workflow_id}/trace")
    def trace(workflow_id: str, p: Principal = Depends(principal)) -> dict:
        return cp.trace(p, workflow_id)

    @app.get("/v1/workflows/{workflow_id}/trace/otlp")
    def trace_otlp(workflow_id: str, p: Principal = Depends(principal)) -> dict:
        from .metrics import to_otlp

        return to_otlp(cp.trace(p, workflow_id))

    # ------------------------------------------------------------------ approvals
    @app.get("/v1/approvals")
    def approvals(status: str = "PENDING", p: Principal = Depends(principal)) -> list[dict]:
        return cp.list_approvals(p, status)

    @app.post("/v1/approvals/{approval_id}/decide")
    def decide(approval_id: str, body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return cp.decide_approval(p, approval_id, str(body.get("decision")), scope=str(body.get("scope_hash", "")),
                                  resolution=body.get("resolution"), note=str(body.get("note", "")))

    # ------------------------------------------------------------------ inbox
    @app.post("/v1/inbox/{consumer}")
    def inbox(consumer: str, body: dict = Body(...), p: Principal = Depends(principal),
              x_message_id: str | None = Header(default=None)) -> dict:
        return cp.receive_event(p, consumer, str(x_message_id or body.get("message_id") or ""), body)

    # ------------------------------------------------------------------ nodes
    @app.post("/v1/nodes/register")
    def register(request: Request, body: dict = Body(...), authorization: str | None = Header(default=None)) -> dict:
        credential = None
        if authorization and authorization.lower().startswith("bearer "):
            credential = cp.authenticate(authorization[7:].strip(), client_ip=_peer(request),
                                         client_cert=_cert(request))
        from ..security.workload_identity import peer_cert_names

        return cp.register_node(enrollment_token=body.get("enrollment_token"), credential=credential,
                                info=body.get("info") or {}, client_cert=_cert(request),
                                client_cert_names=peer_cert_names(request.scope))

    @app.get("/v1/nodes")
    def nodes(p: Principal = Depends(principal)) -> list[dict]:
        return cp.list_nodes(p)

    @app.get("/v1/nodes/{node_id}/history")
    def node_history(node_id: str, p: Principal = Depends(principal)) -> list[dict]:
        return cp.node_history(p, node_id)

    @app.post("/v1/nodes/{node_id}/{action}")
    def node_action(node_id: str, action: str, body: dict = Body(default={}),
                    p: Principal = Depends(principal)) -> Any:
        if action == "claim":
            return cp.claim(p, node_id, int(body.get("max", 1)))
        if action == "heartbeat":
            return cp.heartbeat(p, node_id, list(body.get("leases") or []), stats=body.get("stats"))
        if action == "reports":
            return cp.report(p, node_id, body)
        if action == "effects-begin":
            return cp.effect_begin(p, node_id, body)
        if action == "effects-finish":
            return cp.effect_finish(p, node_id, body)
        if action in ("drain", "undrain", "deregister"):
            return cp.node_admin(p, node_id, action, reason=str(body.get("reason", "")))
        raise DistError("unknown node action")

    # ------------------------------------------------------------------ domain plane (ADR-0017)
    from ..domain.humantasks import HumanTaskAPI
    from ..domain.service import DomainAPI

    dom = DomainAPI(replica.store)
    hts = HumanTaskAPI(replica.store)

    @app.get("/v1/domain/schema")
    def domain_schema(p: Principal = Depends(principal)) -> dict:
        return dom.schema()

    @app.get("/v1/domain/entities")
    def domain_list(type: str | None = None, parent: str | None = None, status: str = "ACTIVE", limit: int = 500,
                    tenant_id: str | None = None, p: Principal = Depends(principal)) -> list[dict]:
        return dom.list(p, etype=type, parent=parent, status=status, limit=limit, tenant_id=tenant_id)

    @app.post("/v1/domain/entities")
    def domain_upsert(body: dict = Body(...), mode: str = "upsert", p: Principal = Depends(principal)) -> dict:
        if mode not in ("upsert", "create", "update"):
            raise DistError("mode must be upsert|create|update")
        return dom.upsert(p, body, mode=mode)

    @app.get("/v1/domain/entities/{ref:path}/history")
    def domain_history(ref: str, tenant_id: str | None = None, p: Principal = Depends(principal)) -> list[dict]:
        return dom.history(p, ref, tenant_id=tenant_id)

    @app.get("/v1/domain/entities/{ref:path}/impact")
    def domain_impact(ref: str, depth: int = 6, tenant_id: str | None = None,
                      p: Principal = Depends(principal)) -> dict:
        return dom.impact(p, ref, depth=depth, tenant_id=tenant_id)

    @app.get("/v1/domain/entities/{ref:path}/facts")
    def domain_facts(ref: str, predicate: str | None = None, as_of: float | None = None, history: bool = False,
                     tenant_id: str | None = None, p: Principal = Depends(principal)) -> list[dict]:
        return dom.facts(p, ref, predicate=predicate, as_of=as_of, history=history, tenant_id=tenant_id)

    @app.post("/v1/domain/entities/{ref:path}/transition")
    def domain_transition(ref: str, body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return dom.transition(p, ref, str(body.get("state")), reason=str(body.get("reason", "")),
                              if_version=body.get("if_version"), tenant_id=body.get("tenant_id"))

    @app.post("/v1/domain/entities/{ref:path}/archive")
    def domain_archive(ref: str, body: dict = Body(default={}), p: Principal = Depends(principal)) -> dict:
        return dom.archive(p, ref, reason=str(body.get("reason", "")), tenant_id=body.get("tenant_id"))

    @app.get("/v1/domain/entities/{ref:path}")
    def domain_get(ref: str, tenant_id: str | None = None, p: Principal = Depends(principal)) -> dict:
        return dom.get(p, ref, tenant_id=tenant_id)

    @app.post("/v1/domain/relations")
    def domain_link(body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return dom.link(p, body)

    @app.post("/v1/domain/facts")
    def domain_fact(body: dict = Body(...), p: Principal = Depends(principal)) -> dict:
        return dom.record_fact(p, body)

    @app.get("/v1/domain/export")
    def domain_export(tenant_id: str | None = None, p: Principal = Depends(principal)) -> dict:
        return dom.export(p, tenant_id=tenant_id)

    @app.post("/v1/domain/import")
    def domain_import(body: dict = Body(...), tenant_id: str | None = None, p: Principal = Depends(principal)) -> dict:
        return dom.import_(p, body, tenant_id=tenant_id)

    # ------------------------------------------------------------------ human work items (ADR-0018)
    @app.get("/v1/human-tasks")
    def human_list(state: str | None = None, workflow_id: str | None = None,
                   p: Principal = Depends(principal)) -> list[dict]:
        return hts.list(p, state=state, workflow_id=workflow_id)

    @app.get("/v1/human-tasks/mine")
    def human_mine(include_closed: bool = False, p: Principal = Depends(principal)) -> list[dict]:
        return hts.mine(p, include_closed=include_closed)

    @app.get("/v1/human-tasks/{htask_id}")
    def human_get(htask_id: str, p: Principal = Depends(principal)) -> dict:
        return hts.get(p, htask_id)

    @app.post("/v1/human-tasks/{htask_id}/{action}")
    def human_action(htask_id: str, action: str, body: dict = Body(default={}),
                     p: Principal = Depends(principal)) -> dict:
        if action == "accept":
            return hts.accept(p, htask_id, if_version=body.get("if_version"))
        if action == "refuse":
            return hts.refuse(p, htask_id, reason=str(body.get("reason", "")))
        if action == "complete":
            return hts.complete(p, htask_id, body.get("output"), note=str(body.get("note", "")))
        if action == "reassign":
            return hts.reassign(p, htask_id, str(body.get("person", "")), reason=str(body.get("reason", "")))
        raise DistError("unknown human-task action")

    # ------------------------------------------------------------------ admin UI
    # Static, same-origin, no inline code (ADR-0031). The page holds no secrets; the bearer token lives in the
    # browser tab's sessionStorage and every action is authorised by the API above.
    admin_headers = {
        "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self';"
                                    " img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Cache-Control": "no-store",
        "Cross-Origin-Opener-Policy": "same-origin",
    }
    # name -> (fixed path, media type); the request value is only a lookup key, never part of a path
    admin_assets = {"admin.js": (WEB / "admin.js", "text/javascript; charset=utf-8"),
                    "admin.css": (WEB / "admin.css", "text/css; charset=utf-8")}

    @app.get("/admin")
    def admin_ui() -> FileResponse:
        return FileResponse(WEB / "admin.html", media_type="text/html; charset=utf-8", headers=admin_headers)

    @app.get("/admin/{asset}")
    def admin_asset(asset: str) -> FileResponse:
        entry = admin_assets.get(asset)
        if entry is None:
            raise NotFound("not found")
        return FileResponse(entry[0], media_type=entry[1], headers=admin_headers)

    return app


def main_server(argv: list[str] | None = None) -> int:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(prog="uao server")
    parser.add_argument("--store", default=os.environ.get("UAO_STORE_URL", "sqlite:///data/uao-dist.db"))
    parser.add_argument("--host", default=os.environ.get("UAO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("UAO_PORT", "8100")))
    parser.add_argument("--replica-id", default=None)
    parser.add_argument("--no-coordinator", action="store_true", help="API-only replica")
    parser.add_argument("--ssl-certfile", default=os.environ.get("UAO_TLS_CERT"))
    parser.add_argument("--ssl-keyfile", default=os.environ.get("UAO_TLS_KEY"))
    parser.add_argument("--ssl-client-ca", default=os.environ.get("UAO_TLS_CLIENT_CA"),
                        help="CA bundle for node client certificates (enables mTLS, ADR-0030)")
    parser.add_argument("--ssl-client-cert-required", action="store_true",
                        default=os.environ.get("UAO_TLS_CLIENT_CERT_REQUIRED") == "1",
                        help="refuse TLS connections without a client certificate (default: optional)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.environ.get("UAO_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    replica = Replica(args.store, replica_id=args.replica_id, run_coordinator=not args.no_coordinator)
    app = create_app(replica)
    tls: dict = {}
    if args.ssl_client_ca:
        import ssl

        from ..security.workload_identity import protocol_class

        if not args.ssl_certfile:
            parser.error("--ssl-client-ca needs --ssl-certfile/--ssl-keyfile")
        tls = {"ssl_ca_certs": args.ssl_client_ca, "http": protocol_class(),
               "ssl_cert_reqs": ssl.CERT_REQUIRED if args.ssl_client_cert_required else ssl.CERT_OPTIONAL}
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning",
                ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile, **tls)
    return 0
