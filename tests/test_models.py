"""Domain model and state-machine tests."""

from __future__ import annotations

import pytest

from uao.errors import InvalidTransition, ValidationError
from uao.models import (
    CapabilityManifest,
    LifecycleState,
    TaskStatus,
    assert_lifecycle_transition,
    assert_task_transition,
)


def _manifest(**overrides):
    data = {
        "manifest_version": "1.0",
        "capability_id": "org.test.tool",
        "name": "Test Tool",
        "description": "A test tool.",
        "kind": "tool",
        "version": "1.0.0",
        "publisher": "Tests",
        "source": {"type": "internal", "digest": "sha256:test"},
        "protocol": "builtin",
        "operations": [
            {
                "name": "run",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
            }
        ],
        "permissions": {},
        "resource_limits": {},
        "risk_class": "low",
        "owner": "tests",
    }
    data.update(overrides)
    return data


def test_manifest_requires_operations():
    with pytest.raises(Exception):
        CapabilityManifest.model_validate(_manifest(operations=[]))


def test_manifest_rejects_duplicate_operations():
    op = {"name": "run", "input_schema": {}, "output_schema": {}}
    with pytest.raises(Exception):
        CapabilityManifest.model_validate(_manifest(operations=[op, op]))


def test_manifest_rejects_bad_capability_id():
    with pytest.raises(Exception):
        CapabilityManifest.model_validate(_manifest(capability_id="Bad ID!"))


def test_task_transition_allows_happy_path():
    assert_task_transition(TaskStatus.PLANNED, TaskStatus.READY)
    assert_task_transition(TaskStatus.READY, TaskStatus.RUNNING)
    assert_task_transition(TaskStatus.RUNNING, TaskStatus.SUCCEEDED)


def test_task_transition_rejects_illegal():
    with pytest.raises(InvalidTransition):
        assert_task_transition(TaskStatus.SUCCEEDED, TaskStatus.RUNNING)
    with pytest.raises(InvalidTransition):
        assert_task_transition(TaskStatus.DRAFT, TaskStatus.SUCCEEDED)


def test_lifecycle_transition_rejects_skip():
    with pytest.raises(InvalidTransition):
        assert_lifecycle_transition(LifecycleState.DISCOVERED, LifecycleState.ACTIVE)


def test_lifecycle_happy_path():
    assert_lifecycle_transition(LifecycleState.APPROVED, LifecycleState.ACTIVE)
    assert_lifecycle_transition(LifecycleState.ACTIVE, LifecycleState.DISABLED)
