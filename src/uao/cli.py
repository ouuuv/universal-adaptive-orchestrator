"""Command-line interface for UAO.

Usage examples::

    uao serve --port 8000
    uao seed
    uao capability list
    uao capability import examples/capabilities/text-normalizer.yaml --activate
    uao goal run --file examples/goals/normalize-and-count.json
    uao workflow show wf_xxx
    uao approval decide apr_xxx --approve --actor alice
    uao roadmap validate
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import Settings
from .models import GoalRequest, LifecycleState, TrustLabel
from .service import UAO


def _print(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _dump(model: Any) -> Any:
    return model.model_dump(mode="json") if hasattr(model, "model_dump") else model


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="uao", description="Universal Adaptive Orchestrator")
    parser.add_argument("--db", help="override the SQLite database path")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the HTTP API and dashboard")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--reload", action="store_true")

    sub.add_parser("init-db", help="create the database schema")
    sub.add_parser("seed", help="register and activate built-in capabilities")

    cap = sub.add_parser("capability", help="manage capabilities")
    cap_sub = cap.add_subparsers(dest="cap_command", required=True)
    cap_list = cap_sub.add_parser("list")
    cap_list.add_argument("--state", choices=[s.value for s in LifecycleState])
    cap_import = cap_sub.add_parser("import")
    cap_import.add_argument("path")
    cap_import.add_argument("--manifest", action="store_true", help="treat path as a manifest file")
    cap_import.add_argument("--activate", action="store_true")
    cap_show = cap_sub.add_parser("show")
    cap_show.add_argument("capability_id")
    cap_advance = cap_sub.add_parser("advance")
    cap_advance.add_argument("capability_id")
    cap_transition = cap_sub.add_parser("transition")
    cap_transition.add_argument("capability_id")
    cap_transition.add_argument("state", choices=[s.value for s in LifecycleState])
    cap_transition.add_argument("--reason", default="")
    cap_health = cap_sub.add_parser("health")
    cap_health.add_argument("capability_id")

    goal = sub.add_parser("goal", help="submit and run goals")
    goal_sub = goal.add_subparsers(dest="goal_command", required=True)
    goal_run = goal_sub.add_parser("run")
    goal_run.add_argument("--file", help="JSON file with a goal request")
    goal_run.add_argument("--goal", help="goal text")
    goal_run.add_argument("--steps", help="JSON file with explicit plan steps")
    goal_run.add_argument("--no-run", action="store_true", help="plan only")

    wf = sub.add_parser("workflow", help="inspect workflows")
    wf_sub = wf.add_subparsers(dest="wf_command", required=True)
    wf_sub.add_parser("list")
    wf_show = wf_sub.add_parser("show")
    wf_show.add_argument("workflow_id")
    wf_run = wf_sub.add_parser("run")
    wf_run.add_argument("workflow_id")
    wf_resume = wf_sub.add_parser("resume")
    wf_resume.add_argument("workflow_id")
    wf_cancel = wf_sub.add_parser("cancel")
    wf_cancel.add_argument("workflow_id")

    apr = sub.add_parser("approval", help="manage approvals")
    apr_sub = apr.add_subparsers(dest="apr_command", required=True)
    apr_list = apr_sub.add_parser("list")
    apr_list.add_argument("--status")
    apr_decide = apr_sub.add_parser("decide")
    apr_decide.add_argument("approval_id")
    group = apr_decide.add_mutually_exclusive_group(required=True)
    group.add_argument("--approve", action="store_true")
    group.add_argument("--reject", action="store_true")
    apr_decide.add_argument("--actor", default="cli")
    apr_decide.add_argument("--note", default="")

    roadmap = sub.add_parser("roadmap", help="work registry")
    rm_sub = roadmap.add_subparsers(dest="rm_command", required=True)
    rm_sub.add_parser("validate")
    rm_list = rm_sub.add_parser("list")
    rm_list.add_argument("--phase")
    rm_list.add_argument("--status")
    rm_evidence = rm_sub.add_parser("evidence")
    rm_evidence.add_argument("work_id")
    rm_evidence.add_argument("evidence")

    manifest = sub.add_parser("manifest", help="manifest utilities")
    man_sub = manifest.add_subparsers(dest="man_command", required=True)
    man_validate = man_sub.add_parser("validate")
    man_validate.add_argument("path")

    memory = sub.add_parser("memory", help="project memory")
    mem_sub = memory.add_subparsers(dest="mem_command", required=True)
    mem_search = mem_sub.add_parser("search")
    mem_search.add_argument("query")
    mem_add = mem_sub.add_parser("add")
    mem_add.add_argument("key")
    mem_add.add_argument("value")
    mem_add.add_argument("--source", required=True)
    mem_add.add_argument("--owner", required=True)
    mem_add.add_argument("--trust", default="unverified", choices=[t.value for t in TrustLabel])

    grant = sub.add_parser("grant", help="capability grants")
    grant_sub = grant.add_subparsers(dest="grant_command", required=True)
    grant_sub.add_parser("list")
    grant_add = grant_sub.add_parser("add")
    grant_add.add_argument("actor")
    grant_add.add_argument("action")
    grant_add.add_argument("resource")

    return parser


def _settings(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    if getattr(args, "db", None):
        settings.db_path = Path(args.db)
    return settings


def main(argv: list[str] | None = None) -> int:
    import sys

    raw = list(sys.argv[1:] if argv is None else argv)
    # Distributed runtime entry points (ADR-0007/0009); the legacy local-mode
    # commands below are unchanged.
    if raw and raw[0] == "server":
        from .distributed.server import main_server

        return main_server(raw[1:])
    if raw and raw[0] == "worker":
        from .distributed.worker import main_worker

        return main_worker(raw[1:])
    if raw and raw[0] == "ot-gateway":
        from .ot.gateway import main_gateway

        return main_gateway(raw[1:])
    if raw and raw[0] == "approval-keygen":
        import argparse
        import json

        from .security.approval_grant import generate_key_file

        p = argparse.ArgumentParser(prog="uao approval-keygen",
                                    description="create the Ed25519 approval-grant signing key (ADR-0027)")
        p.add_argument("--out", required=True, help="private key file to create (mode 0600, never overwritten)")
        a = p.parse_args(raw[1:])
        info = generate_key_file(a.out)
        # the public part goes into the OT gateway config as approval_public_keys: {kid: public_key}
        print(json.dumps(info))
        return 0
    if raw and raw[0] == "audit-verify":
        from .distributed.audit import main_audit_verify

        return main_audit_verify(raw[1:])
    if raw and raw[0] == "erp-sim":
        from .sim.erp import main_erp

        return main_erp(raw[1:])
    if raw and raw[0] == "dist":
        from .distributed.ctl import main_ctl

        return main_ctl(raw[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = _settings(args)

    if args.command == "serve":
        import uvicorn

        from .api import create_app

        host = args.host or settings.host
        port = args.port or settings.port
        app = create_app(settings)
        uvicorn.run(app, host=host, port=port, log_level=settings.log_level)
        return 0

    uao = UAO(settings)
    uao.bootstrap(seed=args.command != "init-db")

    if args.command == "init-db":
        print(f"database ready at {settings.db_path}")
        return 0

    if args.command == "seed":
        from .seed import seed_builtins

        activated = seed_builtins(uao)
        _print({"activated": activated})
        return 0

    if args.command == "capability":
        return _capability(uao, args)
    if args.command == "goal":
        return _goal(uao, args)
    if args.command == "workflow":
        return _workflow(uao, args)
    if args.command == "approval":
        return _approval(uao, args)
    if args.command == "roadmap":
        return _roadmap(uao, args)
    if args.command == "manifest":
        manifest = uao.registry.load_manifest_file(args.path)
        _print({"valid": True, "capability_id": manifest.capability_id})
        return 0
    if args.command == "memory":
        return _memory(uao, args)
    if args.command == "grant":
        return _grant(uao, args)
    parser.error("unknown command")
    return 2


def _capability(uao: UAO, args: argparse.Namespace) -> int:
    if args.cap_command == "list":
        state = LifecycleState(args.state) if args.state else None
        _print(
            [
                {
                    "capability_id": r.manifest.capability_id,
                    "name": r.manifest.name,
                    "kind": r.manifest.kind.value,
                    "state": r.lifecycle_state.value,
                    "health": r.health_status,
                    "risk": r.manifest.risk_class.value,
                }
                for r in uao.registry.list(state=state)
            ]
        )
        return 0
    if args.cap_command == "import":
        if args.manifest:
            result = uao.importer.import_manifest(
                uao.registry.load_manifest_file(args.path).model_dump(mode="json")
            )
        else:
            result = uao.importer.import_path(args.path)
        if args.activate and result.get("capability_id"):
            capability_id = result["capability_id"]
            record = uao.registry.get(capability_id)
            connector = uao.connectors.create(record.manifest)
            uao.registry.set_health(capability_id, connector.health())
            for _ in range(5):
                uao.registry.advance(capability_id, actor="cli")
            result["state"] = uao.registry.get(capability_id).lifecycle_state.value
        _print(result)
        return 0
    if args.cap_command == "show":
        record = uao.registry.get(args.capability_id)
        _print({**_dump(record), "history": uao.registry.history(args.capability_id)})
        return 0
    if args.cap_command == "advance":
        _print(_dump(uao.registry.advance(args.capability_id, actor="cli")))
        return 0
    if args.cap_command == "transition":
        _print(
            _dump(
                uao.registry.transition(
                    args.capability_id, LifecycleState(args.state), actor="cli", reason=args.reason
                )
            )
        )
        return 0
    if args.cap_command == "health":
        record = uao.registry.get(args.capability_id)
        status = uao.connectors.create(record.manifest).health()
        uao.registry.set_health(args.capability_id, status)
        _print({"capability_id": args.capability_id, "health": status})
        return 0
    return 2


def _goal(uao: UAO, args: argparse.Namespace) -> int:
    if args.file:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    else:
        payload = {"goal": args.goal or ""}
    if args.steps:
        payload["steps"] = json.loads(Path(args.steps).read_text(encoding="utf-8"))
    request = GoalRequest.model_validate(payload)
    workflow = uao.workflow.submit(request)
    if not args.no_run:
        workflow = uao.workflow.run(workflow.workflow_id)
    _print(
        {
            "workflow": _dump(workflow),
            "tasks": [_dump(task) for task in uao.workflow.tasks(workflow.workflow_id)],
        }
    )
    return 0


def _workflow(uao: UAO, args: argparse.Namespace) -> int:
    if args.wf_command == "list":
        _print(
            [
                {
                    "workflow_id": w.workflow_id,
                    "goal": w.goal,
                    "status": w.status.value,
                    "created_at": w.created_at.isoformat(),
                }
                for w in uao.workflow.list_workflows()
            ]
        )
        return 0
    if args.wf_command == "show":
        workflow = uao.workflow.get(args.workflow_id)
        _print(
            {
                "workflow": _dump(workflow),
                "tasks": [_dump(t) for t in uao.workflow.tasks(args.workflow_id)],
            }
        )
        return 0
    if args.wf_command == "run":
        workflow = uao.workflow.run(args.workflow_id)
        _print(_dump(workflow))
        return 0
    if args.wf_command == "resume":
        _print(_dump(uao.workflow.resume(args.workflow_id)))
        return 0
    if args.wf_command == "cancel":
        _print(_dump(uao.workflow.cancel(args.workflow_id, actor="cli")))
        return 0
    return 2


def _approval(uao: UAO, args: argparse.Namespace) -> int:
    if args.apr_command == "list":
        _print([_dump(a) for a in uao.workflow.list_approvals(status=args.status)])
        return 0
    if args.apr_command == "decide":
        _print(
            _dump(
                uao.workflow.decide_approval(
                    args.approval_id,
                    approved=args.approve,
                    actor=args.actor,
                    note=args.note,
                )
            )
        )
        return 0
    return 2


def _roadmap(uao: UAO, args: argparse.Namespace) -> int:
    if args.rm_command == "validate":
        problems = uao.roadmap.validate()
        _print({"valid": not problems, "problems": problems, "stats": uao.roadmap.stats()})
        return 0 if not problems else 1
    if args.rm_command == "list":
        _print(
            [
                {
                    "work_id": item.work_id,
                    "phase": item.phase,
                    "title": item.title,
                    "status": item.status,
                    "percent": item.percent_complete,
                }
                for item in uao.roadmap.list_items(phase=args.phase, status=args.status)
            ]
        )
        return 0
    if args.rm_command == "evidence":
        _print(_dump(uao.roadmap.add_evidence(args.work_id, args.evidence)))
        return 0
    return 2


def _memory(uao: UAO, args: argparse.Namespace) -> int:
    if args.mem_command == "search":
        _print([_dump(f) for f in uao.memory.search(args.query)])
        return 0
    if args.mem_command == "add":
        fact = uao.memory.add_fact(
            key=args.key,
            value=args.value,
            source=args.source,
            owner=args.owner,
            trust=TrustLabel(args.trust),
        )
        _print(_dump(fact))
        return 0
    return 2


def _grant(uao: UAO, args: argparse.Namespace) -> int:
    if args.grant_command == "list":
        _print(uao.policy.list_grants())
        return 0
    if args.grant_command == "add":
        _print(_dump(uao.policy.grant(actor=args.actor, action=args.action, resource=args.resource)))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
