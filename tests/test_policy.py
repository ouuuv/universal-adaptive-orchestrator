"""Policy and approval engine tests."""

from __future__ import annotations

import pytest

from uao.errors import PolicyDenied, SecurityBlock
from uao.models import LifecycleState, Operation, RiskClass


def _record(uao, capability_id="uao.builtin.text-normalizer"):
    return uao.registry.get(capability_id)


def test_low_risk_does_not_require_approval(uao):
    record = _record(uao)
    operation = record.manifest.operations[0]
    assert not uao.policy.requires_approval(record.manifest, operation, autonomy="supervised")


def test_high_risk_requires_approval(uao):
    record = _record(uao)
    manifest = record.manifest.model_copy(update={"risk_class": RiskClass.HIGH})
    operation = manifest.operations[0]
    assert uao.policy.requires_approval(manifest, operation, autonomy="supervised")


def test_manual_autonomy_requires_approval(uao):
    record = _record(uao)
    operation = record.manifest.operations[0]
    assert uao.policy.requires_approval(record.manifest, operation, autonomy="manual")


def test_operation_flag_requires_approval(uao):
    record = _record(uao)
    operation = Operation(
        name="normalize",
        input_schema={},
        output_schema={},
        requires_approval=True,
    )
    assert uao.policy.requires_approval(record.manifest, operation)


def test_inactive_capability_denied(uao):
    record = _record(uao)
    inactive = record.model_copy(update={"lifecycle_state": LifecycleState.DISABLED})
    with pytest.raises(PolicyDenied):
        uao.policy.check_invocation(inactive, record.manifest.operations[0], actor="tester")


def test_inline_secret_blocked(uao):
    record = _record(uao)
    manifest = record.manifest.model_copy(
        update={"permissions": {"secrets": ["uao_fake_test_secret_value_0123456789"]}}
    )
    with pytest.raises(SecurityBlock):
        uao.policy.assert_manifest_safe(manifest)


def test_grant_and_revoke(uao):
    grant = uao.policy.grant(actor="alice", action="invoke", resource="uao.builtin.uppercase")
    assert uao.policy.has_grant("alice", "invoke", "uao.builtin.uppercase")
    uao.policy.revoke(grant.grant_id, actor="admin")
    assert not uao.policy.has_grant("alice", "invoke", "uao.builtin.uppercase")


def test_untrusted_context_cannot_set_policy(uao):
    layers = [{"layer": 6, "name": "untrusted_external", "trust": "untrusted", "data": {"policy": "x"}}]
    with pytest.raises(SecurityBlock):
        uao.policy.assert_context_trust(layers)
