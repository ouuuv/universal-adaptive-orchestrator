"""Fixtures for distributed-runtime tests (see harness.py)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import Cluster, EffectSink, drop_test_databases, new_store_url, pg_admin_url  # noqa: E402

KINDS = ["sqlite", "postgresql"]


def pytest_collection_modifyitems(config, items):
    if os.environ.get("UAO_REQUIRE_PG") == "1" and not pg_admin_url():
        raise pytest.UsageError("UAO_REQUIRE_PG=1 but no PostgreSQL available")


def pytest_sessionfinish(session, exitstatus):
    """Drop the per-test PostgreSQL databases (set UAO_KEEP_TEST_DBS=1 to keep them for debugging)."""
    if os.environ.get("UAO_KEEP_TEST_DBS") == "1":
        return
    dropped, failed = drop_test_databases()
    if failed:
        print(f"\nuao: could not drop {len(failed)} test database(s): {failed[:3]}", file=sys.stderr)


@pytest.fixture(params=KINDS)
def store_kind(request) -> str:
    if request.param == "postgresql" and not pg_admin_url():
        pytest.skip("PostgreSQL not available (set UAO_TEST_PG_URL); runs in CI job distributed-postgres")
    only = os.environ.get("UAO_TEST_STORE")
    if only and only != request.param:
        pytest.skip(f"UAO_TEST_STORE={only}")
    return request.param


@pytest.fixture
def store_url(store_kind, tmp_path) -> str:
    return new_store_url(store_kind, tmp_path)


@pytest.fixture
def make_cluster(store_url, tmp_path):
    clusters: list[Cluster] = []

    def _make(replicas: int = 1, env: dict | None = None) -> Cluster:
        c = Cluster(store_url, tmp_path, env=env)
        for _ in range(replicas):
            c.start_replica()
        clusters.append(c)
        return c

    yield _make
    for c in clusters:
        c.close()
        print(c.logs())


@pytest.fixture
def sink():
    s = EffectSink()
    yield s
    s.close()
