"""Goal Interpreter and Planner.

Turns a goal request into a validated DAG of tasks. Two modes are supported:

* explicit steps supplied by the caller (deterministic, recommended), and
* a keyword-matching heuristic that chains the best-matching active
  capabilities. The heuristic is intentionally simple and documented; it is not
  an LLM and never invents capabilities that are not registered.
"""

from __future__ import annotations

import re
from typing import Any

from .errors import ValidationError
from .models import (
    CapabilityRecord,
    GoalRequest,
    LifecycleState,
    Plan,
    PlanStep,
    Priority,
    new_id,
)
from .registry import CapabilityRegistry

TOKEN = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)
TEMPLATE = re.compile(r"\$\{([a-zA-Z0-9_\-]+)\.([a-zA-Z0-9_.\-]+)\}")


def _tokens(text: str) -> set[str]:
    return {t for t in TOKEN.split(text.lower()) if len(t) > 1}


class GoalInterpreter:
    def interpret(self, request: GoalRequest) -> GoalRequest:
        if not request.goal.strip():
            raise ValidationError("goal must not be empty")
        if request.steps:
            ids = [step.id for step in request.steps]
            if len(ids) != len(set(ids)):
                raise ValidationError("duplicate step ids in plan")
        return request


class Planner:
    def __init__(self, registry: CapabilityRegistry, *, max_depth: int = 12) -> None:
        self.registry = registry
        self.max_depth = max_depth

    def plan(self, request: GoalRequest, *, workflow_id: str | None = None) -> Plan:
        workflow_id = workflow_id or new_id("wf")
        if request.steps:
            steps = [step.model_copy(deep=True) for step in request.steps]
            notes = ["explicit plan"]
        else:
            steps, notes = self._heuristic_steps(request)
        self._validate(steps)
        edges = [(dep, step.id) for step in steps for dep in step.depends_on]
        return Plan(workflow_id=workflow_id, steps=steps, edges=edges, notes=notes)

    # ------------------------------------------------------------------ validation
    def _validate(self, steps: list[PlanStep]) -> None:
        if not steps:
            raise ValidationError("plan has no steps")
        ids = {step.id for step in steps}
        if len(ids) != len(steps):
            raise ValidationError("duplicate step ids")
        for step in steps:
            if step.capability not in {r.manifest.capability_id for r in self.registry.list()}:
                raise ValidationError(f"unknown capability in plan: {step.capability}")
            for dep in step.depends_on:
                if dep not in ids:
                    raise ValidationError(f"step {step.id} depends on unknown {dep}")
        self._assert_acyclic(steps)
        depth = self._depth(steps)
        if depth > self.max_depth:
            raise ValidationError(f"plan depth {depth} exceeds limit {self.max_depth}")

    @staticmethod
    def _assert_acyclic(steps: list[PlanStep]) -> None:
        graph = {step.id: list(step.depends_on) for step in steps}
        state: dict[str, int] = {}

        def visit(node: str, stack: list[str]) -> None:
            state[node] = 1
            for dep in graph.get(node, []):
                if state.get(dep) == 1:
                    raise ValidationError("dependency cycle: " + " -> ".join(stack + [dep]))
                if state.get(dep, 0) == 0:
                    visit(dep, stack + [dep])
            state[node] = 2

        for node in graph:
            if state.get(node, 0) == 0:
                visit(node, [node])

    @staticmethod
    def _depth(steps: list[PlanStep]) -> int:
        graph = {step.id: list(step.depends_on) for step in steps}
        memo: dict[str, int] = {}

        def depth(node: str) -> int:
            if node in memo:
                return memo[node]
            deps = graph.get(node, [])
            memo[node] = 1 + (max((depth(d) for d in deps), default=0))
            return memo[node]

        return max((depth(node) for node in graph), default=0)

    # ------------------------------------------------------------------ heuristic
    def _heuristic_steps(self, request: GoalRequest) -> tuple[list[PlanStep], list[str]]:
        goal_tokens = _tokens(request.goal)
        scored: list[tuple[float, CapabilityRecord]] = []
        for record in self.registry.list(state=LifecycleState.ACTIVE):
            manifest = record.manifest
            corpus = " ".join(
                [manifest.name, manifest.description, " ".join(manifest.tags)]
                + [op.name for op in manifest.operations]
            )
            overlap = goal_tokens & _tokens(corpus)
            if overlap:
                scored.append((len(overlap) / max(len(goal_tokens), 1), record))
        if not scored:
            raise ValidationError(
                "no active capability matches the goal; register and activate one first"
            )
        scored.sort(key=lambda item: item[0], reverse=True)
        chosen = [record for _, record in scored[:3]]

        steps: list[PlanStep] = []
        previous: PlanStep | None = None
        for index, record in enumerate(chosen):
            operation = record.manifest.operations[0]
            step = PlanStep(
                id=f"step{index + 1}",
                capability=record.manifest.capability_id,
                operation=operation.name,
                input={"text": request.goal} if index == 0 else {},
                depends_on=[previous.id] if previous else [],
                priority=Priority.MEDIUM,
            )
            if previous is not None:
                step.input = {"text": f"${{{previous.id}.normalized_text}}"}
            steps.append(step)
            previous = step
        return steps, ["heuristic plan from keyword matching"]

    # ------------------------------------------------------------------ templates
    @staticmethod
    def resolve_input(payload: Any, outputs: dict[str, Any]) -> Any:
        """Resolve ``${task_id.field}`` references against completed outputs."""
        if isinstance(payload, dict):
            return {key: Planner.resolve_input(value, outputs) for key, value in payload.items()}
        if isinstance(payload, list):
            return [Planner.resolve_input(value, outputs) for value in payload]
        if isinstance(payload, str):
            match = TEMPLATE.fullmatch(payload)
            if match:
                task_id, path = match.groups()
                return _lookup(outputs.get(task_id), path)
            return TEMPLATE.sub(lambda m: str(_lookup(outputs.get(m.group(1)), m.group(2))), payload)
        return payload


def _lookup(source: Any, path: str) -> Any:
    current = source
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            index = int(part)
            current = current[index] if index < len(current) else None
        else:
            return None
    return current
