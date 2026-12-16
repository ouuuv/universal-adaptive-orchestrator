"""Importer and source inspection tests."""

from __future__ import annotations

import json
from pathlib import Path

from uao.models import LifecycleState

MANIFEST = {
    "manifest_version": "1.0",
    "capability_id": "org.test.imported",
    "name": "Imported Tool",
    "description": "Imported by tests.",
    "kind": "tool",
    "version": "1.0.0",
    "publisher": "Tests",
    "source": {"type": "file", "digest": "sha256:imported"},
    "protocol": "builtin",
    "operations": [{"name": "run", "input_schema": {}, "output_schema": {}}],
    "permissions": {},
    "resource_limits": {},
    "risk_class": "low",
    "owner": "tests",
    "provenance": {"source_digest": "sha256:imported"},
}


def test_import_manifest_quarantines(uao):
    result = uao.importer.import_manifest(MANIFEST, actor="tester")
    assert result["state"] == LifecycleState.QUARANTINED.value
    record = uao.registry.get("org.test.imported")
    assert record.lifecycle_state is LifecycleState.QUARANTINED


def test_import_path_detects_manifest(uao, tmp_path):
    source = tmp_path / "pkg"
    source.mkdir()
    (source / "capability-manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (source / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    report = uao.importer.import_path(source, actor="tester")
    assert report["capability_id"] == "org.test.imported"
    assert report["digest"].startswith("sha256:")
    assert any(marker["kind"] == "python-project" for marker in report["markers"])
    assert Path(report["quarantine_path"]).exists()


def test_import_path_flags_secrets(uao, tmp_path):
    source = tmp_path / "leaky"
    source.mkdir()
    (source / "config.py").write_text("API_KEY = 'uao_fake_test_secret_value_0123456789'\n")
    report = uao.importer.import_path(source, actor="tester")
    assert "possible-secret" in report["risk_flags"]


def test_import_path_flags_executables(uao, tmp_path):
    source = tmp_path / "bin"
    source.mkdir()
    script = source / "run.sh"
    script.write_text("#!/bin/sh\necho hi\n")
    script.chmod(0o755)
    report = uao.importer.import_path(source, actor="tester")
    assert "executable" in report["risk_flags"]


def test_invalid_manifest_is_a_finding(uao, tmp_path):
    source = tmp_path / "bad"
    source.mkdir()
    (source / "capability-manifest.json").write_text('{"manifest_version": "1.0"}')
    report = uao.importer.import_path(source, actor="tester")
    assert report["capability_id"] is None
    assert "invalid-manifest" in report["risk_flags"]
