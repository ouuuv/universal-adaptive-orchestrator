"""End-to-end integration test: import -> activate -> run -> verify evidence."""

from __future__ import annotations

import json
from pathlib import Path

from uao.models import GoalRequest, LifecycleState, TaskStatus, WorkflowStatus

ROOT = Path(__file__).resolve().parents[1]


def _activate(uao, manifest_path: Path) -> str:
    manifest = uao.registry.load_manifest_file(manifest_path)
    uao.importer.import_manifest(manifest.model_dump(mode="json"), actor="integration")
    record = uao.registry.get(manifest.capability_id)
    uao.registry.set_health(
        manifest.capability_id, uao.connectors.create(record.manifest).health()
    )
    for _ in range(5):
        uao.registry.advance(manifest.capability_id, actor="integration")
    return manifest.capability_id


def test_full_lifecycle(uao):
    capability_id = _activate(uao, ROOT / "examples/capabilities/process-echo.yaml")
    record = uao.registry.get(capability_id)
    assert record.lifecycle_state is LifecycleState.ACTIVE

    goal = GoalRequest.model_validate(
        json.loads((ROOT / "examples/goals/process-echo.json").read_text())
    )
    workflow = uao.workflow.run(uao.workflow.submit(goal).workflow_id)
    assert workflow.status is WorkflowStatus.SUCCEEDED

    task = uao.workflow.tasks(workflow.workflow_id)[0]
    assert task.status is TaskStatus.SUCCEEDED
    assert task.output == {"echo": {"message": "hello from uao"}}
    assert task.trust_label.value == "validated"

    artifacts = uao.db.query(
        "SELECT * FROM artifacts WHERE task_id = ?", (task.task_id,)
    )
    assert len(artifacts) == 1
    assert artifacts[0]["digest"].startswith("sha256:")

    snapshots = uao.context.for_task(task.task_id)
    assert snapshots and snapshots[0].digest.startswith("sha256:")

    audit = uao.audit.list(limit=100)
    actions = {entry["action"] for entry in audit}
    assert "capability.invoke" in actions
    assert "workflow.submit" in actions

    events = uao.events.list(workflow_id=workflow.workflow_id, limit=100)
    assert any(event.type == "workflow.finished" for event in events)


def test_multi_capability_chain(uao):
    goal = GoalRequest.model_validate(
        json.loads((ROOT / "examples/goals/normalize-and-count.json").read_text())
    )
    workflow = uao.workflow.run(uao.workflow.submit(goal).workflow_id)
    tasks = uao.workflow.tasks(workflow.workflow_id)
    assert workflow.status is WorkflowStatus.SUCCEEDED
    assert len(tasks) == 2
    assert tasks[1].output["words"] == 9
