"""Capability registry lifecycle tests."""

from __future__ import annotations

import pytest

from uao.errors import NotFoundError, ValidationError
from uao.models import LifecycleState


def _manifest(capability_id="org.test.registry-tool", **overrides):
    data = {
        "manifest_version": "1.0",
        "capability_id": capability_id,
        "name": "Registry Tool",
        "description": "Tool used by registry tests.",
        "kind": "tool",
        "version": "1.0.0",
        "publisher": "Tests",
        "source": {"type": "internal", "digest": "sha256:registry"},
        "protocol": "builtin",
        "operations": [
            {"name": "run", "input_schema": {}, "output_schema": {}}
        ],
        "permissions": {},
        "resource_limits": {},
        "risk_class": "low",
        "owner": "tests",
        "provenance": {"source_digest": "sha256:registry"},
    }
    data.update(overrides)
    return data


def test_register_and_get(uao):
    manifest = uao.registry.load_manifest(_manifest())
    record = uao.registry.register(manifest, actor="tester")
    assert record.lifecycle_state is LifecycleState.DISCOVERED
    assert uao.registry.get("org.test.registry-tool").manifest.version == "1.0.0"


def test_duplicate_registration_rejected(uao):
    manifest = uao.registry.load_manifest(_manifest())
    uao.registry.register(manifest)
    with pytest.raises(ValidationError):
        uao.registry.register(manifest)


def test_unknown_capability_raises(uao):
    with pytest.raises(NotFoundError):
        uao.registry.get("org.test.missing")


def test_activation_requires_health(uao):
    manifest = uao.registry.load_manifest(_manifest())
    uao.registry.register(manifest)
    for _ in range(4):
        uao.registry.advance("org.test.registry-tool", actor="tester")
    uao.registry.set_health("org.test.registry-tool", "unhealthy")
    with pytest.raises(ValidationError):
        uao.registry.advance("org.test.registry-tool", actor="tester")


def test_activation_requires_owner(uao):
    manifest = uao.registry.load_manifest(_manifest(owner=""))
    uao.registry.register(manifest)
    uao.registry.set_health("org.test.registry-tool", "healthy")
    for _ in range(4):
        uao.registry.advance("org.test.registry-tool", actor="tester")
    with pytest.raises(ValidationError):
        uao.registry.advance("org.test.registry-tool", actor="tester")


def test_full_lifecycle_and_history(uao):
    manifest = uao.registry.load_manifest(_manifest())
    uao.registry.register(manifest)
    uao.registry.set_health("org.test.registry-tool", "healthy")
    for _ in range(5):
        uao.registry.advance("org.test.registry-tool", actor="tester")
    record = uao.registry.get("org.test.registry-tool")
    assert record.lifecycle_state is LifecycleState.ACTIVE
    history = uao.registry.history("org.test.registry-tool")
    assert [h["to_state"] for h in history][-1] == "ACTIVE"


def test_disable_active_capability(uao):
    manifest = uao.registry.load_manifest(_manifest())
    uao.registry.register(manifest)
    uao.registry.set_health("org.test.registry-tool", "healthy")
    for _ in range(5):
        uao.registry.advance("org.test.registry-tool", actor="tester")
    record = uao.registry.transition(
        "org.test.registry-tool", LifecycleState.DISABLED, actor="tester", reason="maintenance"
    )
    assert record.lifecycle_state is LifecycleState.DISABLED
