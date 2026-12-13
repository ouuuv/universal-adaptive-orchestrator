"""Planner and goal interpreter tests."""

from __future__ import annotations

import pytest

from uao.errors import ValidationError
from uao.models import GoalRequest, PlanStep
from uao.planner import Planner


def test_explicit_plan_builds_edges(uao, normalize_goal):
    plan = uao.workflow.planner.plan(normalize_goal)
    assert len(plan.steps) == 2
    assert ("normalize", "count") in plan.edges


def test_unknown_capability_rejected(uao):
    request = GoalRequest(
        goal="x",
        steps=[PlanStep(id="a", capability="org.missing", operation="run")],
    )
    with pytest.raises(ValidationError):
        uao.workflow.planner.plan(request)


def test_cycle_rejected(uao):
    request = GoalRequest(
        goal="x",
        steps=[
            PlanStep(
                id="a",
                capability="uao.builtin.text-normalizer",
                operation="normalize",
                depends_on=["b"],
            ),
            PlanStep(
                id="b",
                capability="uao.builtin.word-counter",
                operation="count",
                depends_on=["a"],
            ),
        ],
    )
    with pytest.raises(ValidationError):
        uao.workflow.planner.plan(request)


def test_duplicate_step_ids_rejected(uao):
    request = GoalRequest(
        goal="x",
        steps=[
            PlanStep(id="a", capability="uao.builtin.text-normalizer", operation="normalize"),
            PlanStep(id="a", capability="uao.builtin.word-counter", operation="count"),
        ],
    )
    with pytest.raises(ValidationError):
        uao.workflow.planner.plan(request)


def test_heuristic_plan_matches_active_capabilities(uao):
    request = GoalRequest(goal="normalize text and count words")
    plan = uao.workflow.planner.plan(request)
    assert plan.steps
    assert all(step.capability.startswith("uao.builtin.") for step in plan.steps)


def test_template_resolution():
    outputs = {"normalize": {"normalized_text": "hello world"}}
    resolved = Planner.resolve_input({"text": "${normalize.normalized_text}"}, outputs)
    assert resolved == {"text": "hello world"}


def test_template_resolution_nested():
    outputs = {"a": {"b": {"c": 7}}}
    resolved = Planner.resolve_input({"x": ["${a.b.c}", "static"]}, outputs)
    assert resolved == {"x": [7, "static"]}
