"""Workflow engine tests: success, retry, approval, cancel, idempotency."""

from __future__ import annotations

import pytest

from uao.models import GoalRequest, PlanStep, TaskStatus, WorkflowStatus


def _step(id, capability, operation, input=None, depends_on=None):
    return PlanStep(
        id=id,
        capability=capability,
        operation=operation,
        input=input or {},
        depends_on=depends_on or [],
    )


def test_end_to_end_success(uao, normalize_goal):
    workflow = uao.workflow.submit(normalize_goal)
    workflow = uao.workflow.run(workflow.workflow_id)
    assert workflow.status is WorkflowStatus.SUCCEEDED
    tasks = uao.workflow.tasks(workflow.workflow_id)
    assert all(task.status is TaskStatus.SUCCEEDED for task in tasks)
    count_task = [t for t in tasks if t.operation == "count"][0]
    assert count_task.output["words"] == 9


def test_retry_then_fail(uao):
    request = GoalRequest(
        goal="fail",
        steps=[_step("f", "uao.builtin.failing-tool", "fail", {"message": "boom"})],
    )
    workflow = uao.workflow.run(uao.workflow.submit(request).workflow_id)
    task = uao.workflow.tasks(workflow.workflow_id)[0]
    assert workflow.status is WorkflowStatus.FAILED
    assert task.attempt == 3
    assert task.error["category"] == "TRANSIENT_UNAVAILABLE"


def test_partial_failure_cancels_dependents(uao):
    request = GoalRequest(
        goal="partial",
        steps=[
            _step("a", "uao.builtin.uppercase", "transform", {"text": "hi"}),
            _step("b", "uao.builtin.failing-tool", "fail", {"message": "boom"}, ["a"]),
            _step("c", "uao.builtin.word-counter", "count", {"text": "hi"}, ["b"]),
        ],
    )
    workflow = uao.workflow.run(uao.workflow.submit(request).workflow_id)
    statuses = {t.task_id.split(":")[-1]: t.status for t in uao.workflow.tasks(workflow.workflow_id)}
    assert workflow.status is WorkflowStatus.PARTIAL
    assert statuses["a"] is TaskStatus.SUCCEEDED
    assert statuses["b"] is TaskStatus.FAILED
    assert statuses["c"] is TaskStatus.CANCELED


def test_approval_pause_and_resume(uao):
    request = GoalRequest(
        goal="approve",
        steps=[_step("review", "uao.builtin.human-review", "review", {"prompt": "ok?"})],
    )
    workflow = uao.workflow.run(uao.workflow.submit(request).workflow_id)
    assert workflow.status is WorkflowStatus.WAITING_APPROVAL
    approvals = uao.workflow.list_approvals(status="PENDING")
    assert len(approvals) == 1
    uao.workflow.decide_approval(approvals[0].approval_id, approved=True, actor="alice")
    workflow = uao.workflow.resume(workflow.workflow_id)
    assert workflow.status is WorkflowStatus.SUCCEEDED
    task = uao.workflow.tasks(workflow.workflow_id)[0]
    assert task.output["approved"] is True


def test_rejected_approval_fails_task(uao):
    request = GoalRequest(
        goal="approve",
        steps=[_step("review", "uao.builtin.human-review", "review", {"prompt": "ok?"})],
    )
    workflow = uao.workflow.run(uao.workflow.submit(request).workflow_id)
    approval = uao.workflow.list_approvals(status="PENDING")[0]
    uao.workflow.decide_approval(approval.approval_id, approved=False, actor="alice")
    workflow = uao.workflow.resume(workflow.workflow_id)
    assert workflow.status is WorkflowStatus.FAILED


def test_cancel_workflow(uao):
    request = GoalRequest(
        goal="approve",
        steps=[_step("review", "uao.builtin.human-review", "review", {"prompt": "ok?"})],
    )
    workflow = uao.workflow.run(uao.workflow.submit(request).workflow_id)
    workflow = uao.workflow.cancel(workflow.workflow_id, actor="alice")
    assert workflow.status is WorkflowStatus.CANCELED


def test_idempotent_invocation(uao, normalize_goal):
    workflow = uao.workflow.run(uao.workflow.submit(normalize_goal).workflow_id)
    task = [t for t in uao.workflow.tasks(workflow.workflow_id) if t.operation == "normalize"][0]
    before = len(uao.db.query("SELECT * FROM artifacts WHERE task_id = ?", (task.task_id,)))
    first = uao.delegation.invoke(task, workflow)
    second = uao.delegation.invoke(task, workflow)
    after = len(uao.db.query("SELECT * FROM artifacts WHERE task_id = ?", (task.task_id,)))
    assert first.output == second.output
    assert before == after


def test_workflow_events_recorded(uao, normalize_goal):
    workflow = uao.workflow.run(uao.workflow.submit(normalize_goal).workflow_id)
    events = uao.events.list(workflow_id=workflow.workflow_id, limit=100)
    types = {event.type for event in events}
    assert "workflow.planned" in types
    assert "task.succeeded" in types
    assert "workflow.finished" in types
