"""HTTP API (FastAPI).

Exposes the control plane: capabilities, imports, goals/workflows, tasks,
approvals, events, audit, roadmap, memory and metrics. The same container is
used by the CLI, so the API is a thin transport layer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings
from .errors import UAOError
from .models import GoalRequest, LifecycleState, TrustLabel
from .service import UAO

WEB_DIR = Path(__file__).parent / "web"


class ImportRequest(BaseModel):
    manifest: dict[str, Any] | None = None
    path: str | None = None
    actor: str = "api"


class TransitionRequest(BaseModel):
    to_state: LifecycleState
    actor: str = "api"
    reason: str = ""


class ActorRequest(BaseModel):
    actor: str = "api"


class ApprovalDecision(BaseModel):
    approved: bool
    actor: str = "api"
    note: str = ""


class EvidenceRequest(BaseModel):
    evidence: str = Field(min_length=1)


class MemoryRequest(BaseModel):
    key: str
    value: Any
    source: str
    owner: str
    trust: TrustLabel = TrustLabel.UNVERIFIED
    scope: str = "default"


class GrantRequest(BaseModel):
    actor: str
    action: str
    resource: str
    scope: str = "*"
    granted_by: str = "api"


def _dump(model: Any) -> Any:
    if hasattr(model, "model_dump"):
        return model.model_dump(mode="json")
    return model


def create_app(settings: Settings | None = None, uao: UAO | None = None) -> FastAPI:
    uao = uao or UAO(settings)
    uao.bootstrap()

    app = FastAPI(
        title="Universal Adaptive Orchestrator",
        version="0.1.0",
        description="Capability-centric coordination platform (UAO).",
    )
    app.state.uao = uao

    @app.exception_handler(UAOError)
    async def _uao_error(_: Request, exc: UAOError) -> JSONResponse:
        status = 404 if exc.__class__.__name__ == "NotFoundError" else 400
        if exc.category.value in ("AUTHORIZATION", "SECURITY_BLOCK"):
            status = 403
        return JSONResponse(status_code=status, content={"error": exc.to_dict()})

    # ------------------------------------------------------------------ system
    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": "0.1.0",
            "capabilities": len(uao.registry.list()),
            "workflows": len(uao.workflow.list_workflows(limit=1000)),
        }

    @app.get("/metrics")
    def metrics() -> dict[str, Any]:
        snapshot = uao.metrics.snapshot()
        snapshot["gauges"].update(
            {
                "capabilities_total": len(uao.registry.list()),
                "capabilities_active": len(uao.registry.list(state=LifecycleState.ACTIVE)),
                "workflows_total": len(uao.workflow.list_workflows(limit=1000)),
            }
        )
        return snapshot

    @app.get("/api/connectors")
    def connectors() -> dict[str, Any]:
        return {"protocols": uao.connectors.protocols()}

    # ------------------------------------------------------------------ capabilities
    @app.get("/api/capabilities")
    def list_capabilities(
        state: LifecycleState | None = None, kind: str | None = None
    ) -> list[dict[str, Any]]:
        return [_dump(record) for record in uao.registry.list(state=state, kind=kind)]

    @app.post("/api/capabilities/import")
    def import_capability(body: ImportRequest) -> dict[str, Any]:
        if body.manifest:
            return uao.importer.import_manifest(body.manifest, actor=body.actor)
        if body.path:
            return uao.importer.import_path(body.path, actor=body.actor)
        return JSONResponse(
            status_code=400, content={"error": "provide either manifest or path"}
        )

    @app.post("/api/imports/{import_id}/test")
    def test_import_in_isolation(import_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return uao.importer.test_in_isolation(
            import_id, str(body.get("operation") or ""), body.get("input") or {},
            actor=str(body.get("actor") or "api"))

    @app.get("/api/capabilities/{capability_id}")
    def get_capability(capability_id: str) -> dict[str, Any]:
        record = uao.registry.get(capability_id)
        return {**_dump(record), "history": uao.registry.history(capability_id)}

    @app.post("/api/capabilities/{capability_id}/transition")
    def transition_capability(capability_id: str, body: TransitionRequest) -> dict[str, Any]:
        return _dump(
            uao.registry.transition(
                capability_id, body.to_state, actor=body.actor, reason=body.reason
            )
        )

    @app.post("/api/capabilities/{capability_id}/advance")
    def advance_capability(capability_id: str, body: ActorRequest) -> dict[str, Any]:
        return _dump(uao.registry.advance(capability_id, actor=body.actor))

    @app.post("/api/capabilities/{capability_id}/health")
    def check_health(capability_id: str) -> dict[str, Any]:
        record = uao.registry.get(capability_id)
        connector = uao.connectors.create(record.manifest)
        status = connector.health()
        uao.registry.set_health(capability_id, status)
        return {"capability_id": capability_id, "health": status}

    # ------------------------------------------------------------------ goals
    @app.post("/api/goals")
    def submit_goal(body: GoalRequest, run: bool = Query(default=True)) -> dict[str, Any]:
        workflow = uao.workflow.submit(body)
        if run:
            workflow = uao.workflow.run(workflow.workflow_id)
        return {
            "workflow": _dump(workflow),
            "tasks": [_dump(task) for task in uao.workflow.tasks(workflow.workflow_id)],
        }

    # ------------------------------------------------------------------ workflows
    @app.get("/api/workflows")
    def list_workflows(limit: int = 100) -> list[dict[str, Any]]:
        return [_dump(workflow) for workflow in uao.workflow.list_workflows(limit=limit)]

    @app.get("/api/workflows/{workflow_id}")
    def get_workflow(workflow_id: str) -> dict[str, Any]:
        workflow = uao.workflow.get(workflow_id)
        return {
            "workflow": _dump(workflow),
            "tasks": [_dump(task) for task in uao.workflow.tasks(workflow_id)],
        }

    @app.post("/api/workflows/{workflow_id}/run")
    def run_workflow(workflow_id: str) -> dict[str, Any]:
        workflow = uao.workflow.run(workflow_id)
        return {
            "workflow": _dump(workflow),
            "tasks": [_dump(task) for task in uao.workflow.tasks(workflow_id)],
        }

    @app.post("/api/workflows/{workflow_id}/resume")
    def resume_workflow(workflow_id: str) -> dict[str, Any]:
        workflow = uao.workflow.resume(workflow_id)
        return {
            "workflow": _dump(workflow),
            "tasks": [_dump(task) for task in uao.workflow.tasks(workflow_id)],
        }

    @app.post("/api/workflows/{workflow_id}/cancel")
    def cancel_workflow(workflow_id: str, body: ActorRequest) -> dict[str, Any]:
        return _dump(uao.workflow.cancel(workflow_id, actor=body.actor))

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: str) -> dict[str, Any]:
        task = uao.workflow.get_task(task_id)
        return {
            "task": _dump(task),
            "context": [_dump(snapshot) for snapshot in uao.context.for_task(task_id)],
        }

    # ------------------------------------------------------------------ approvals
    @app.get("/api/approvals")
    def list_approvals(status: str | None = None) -> list[dict[str, Any]]:
        return [_dump(approval) for approval in uao.workflow.list_approvals(status=status)]

    @app.post("/api/approvals/{approval_id}/decide")
    def decide_approval(approval_id: str, body: ApprovalDecision) -> dict[str, Any]:
        approval = uao.workflow.decide_approval(
            approval_id, approved=body.approved, actor=body.actor, note=body.note
        )
        return _dump(approval)

    # ------------------------------------------------------------------ events / audit
    @app.get("/api/events")
    def list_events(
        workflow_id: str | None = None,
        task_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        events = uao.events.list(workflow_id=workflow_id, task_id=task_id, limit=limit)
        return [_dump(event) for event in events]

    @app.get("/api/audit")
    def list_audit(limit: int = 200) -> list[dict[str, Any]]:
        return uao.audit.list(limit=limit)

    # ------------------------------------------------------------------ roadmap
    @app.get("/api/roadmap")
    def list_roadmap(phase: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        return [_dump(item) for item in uao.roadmap.list_items(phase=phase, status=status)]

    @app.get("/api/roadmap/stats")
    def roadmap_stats() -> dict[str, Any]:
        return {**uao.roadmap.stats(), "problems": uao.roadmap.validate()}

    @app.post("/api/roadmap/{work_id}/evidence")
    def add_evidence(work_id: str, body: EvidenceRequest) -> dict[str, Any]:
        return _dump(uao.roadmap.add_evidence(work_id, body.evidence))

    # ------------------------------------------------------------------ memory / grants
    @app.get("/api/memory")
    def search_memory(q: str = Query(default="")) -> list[dict[str, Any]]:
        return [_dump(fact) for fact in uao.memory.search(q)]

    @app.post("/api/memory")
    def add_memory(body: MemoryRequest) -> dict[str, Any]:
        fact = uao.memory.add_fact(
            key=body.key,
            value=body.value,
            source=body.source,
            owner=body.owner,
            trust=body.trust,
            scope=body.scope,
        )
        return _dump(fact)

    @app.get("/api/grants")
    def list_grants() -> list[dict[str, Any]]:
        return uao.policy.list_grants()

    @app.post("/api/grants")
    def create_grant(body: GrantRequest) -> dict[str, Any]:
        return _dump(uao.policy.grant(**body.model_dump()))

    # ------------------------------------------------------------------ static UI
    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")

    return app

