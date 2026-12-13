"""Shared pytest fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from uao.config import Settings
from uao.models import GoalRequest
from uao.service import UAO

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "uao.db",
        store_root=tmp_path / "store",
        roadmap_path=ROOT / "roadmap" / "ROADMAP.csv",
        schema_dir=ROOT / "schemas",
        max_parallel=4,
        max_attempts=3,
        task_timeout_seconds=15,
    )


@pytest.fixture()
def uao(settings: Settings) -> UAO:
    instance = UAO(settings)
    instance.bootstrap()
    return instance


@pytest.fixture()
def client(settings: Settings):
    from fastapi.testclient import TestClient

    from uao.api import create_app

    app = create_app(settings)
    return TestClient(app)


@pytest.fixture()
def normalize_goal() -> GoalRequest:
    data = json.loads((ROOT / "examples" / "goals" / "normalize-and-count.json").read_text())
    return GoalRequest.model_validate(data)
