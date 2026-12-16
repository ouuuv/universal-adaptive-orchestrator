"""Manifest schemas inside the package (CR-0006 D-8).

Testing the installed wheel outside the repository showed that ``Settings.schema_dir`` defaulted to
``./schemas`` (relative to the working directory) and that the registry skipped JSON-Schema validation when the
file was absent: an installed ``uao`` accepted manifests the schema forbids. The schemas now ship in the package,
are the default, and a configured but missing schema fails closed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from uao.config import PACKAGED_SCHEMA_DIR, Settings
from uao.db import Database
from uao.errors import ValidationError
from uao.events import EventStore
from uao.audit import AuditLog
from uao.registry import CapabilityRegistry

ROOT = Path(__file__).resolve().parent.parent


def _registry(tmp_path, schema_dir):
    db = Database(str(tmp_path / "uao.db"))
    db.init_schema()
    events = EventStore(db)
    return CapabilityRegistry(db, events, AuditLog(db), schema_dir)


def test_packaged_schemas_match_the_repository_schemas():
    names = sorted(p.name for p in (ROOT / "schemas").glob("*.json"))
    assert names == sorted(p.name for p in PACKAGED_SCHEMA_DIR.glob("*.json")) and names
    for name in names:
        assert (PACKAGED_SCHEMA_DIR / name).read_bytes() == (ROOT / "schemas" / name).read_bytes(), name


def test_default_schema_dir_is_the_packaged_copy_independent_of_cwd(tmp_path, monkeypatch):
    monkeypatch.delenv("UAO_SCHEMA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./schemas here
    assert Settings.from_env().schema_dir == PACKAGED_SCHEMA_DIR == Settings().schema_dir
    reg = _registry(tmp_path, Settings.from_env().schema_dir)
    with pytest.raises(ValidationError, match="manifest schema violation"):
        reg.load_manifest({"capability_id": "x"})  # rejected by the JSON Schema, not only by the model


def test_configured_but_missing_schema_fails_closed(tmp_path):
    reg = _registry(tmp_path, tmp_path / "no-such-dir")
    with pytest.raises(ValidationError, match="manifest schema not found"):
        reg.load_manifest({"capability_id": "x"})
