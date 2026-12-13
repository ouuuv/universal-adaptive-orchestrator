"""HTTP API smoke tests."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_capabilities_listed(client):
    response = client.get("/api/capabilities")
    assert response.status_code == 200
    ids = {item["manifest"]["capability_id"] for item in response.json()}
    assert "uao.builtin.text-normalizer" in ids


def test_goal_run(client):
    goal = json.loads((ROOT / "examples/goals/normalize-and-count.json").read_text())
    response = client.post("/api/goals?run=true", json=goal)
    assert response.status_code == 200
    body = response.json()
    assert body["workflow"]["status"] == "SUCCEEDED"
    assert len(body["tasks"]) == 2


def test_workflow_detail(client):
    goal = json.loads((ROOT / "examples/goals/normalize-and-count.json").read_text())
    workflow_id = client.post("/api/goals?run=true", json=goal).json()["workflow"]["workflow_id"]
    response = client.get(f"/api/workflows/{workflow_id}")
    assert response.status_code == 200
    assert response.json()["workflow"]["workflow_id"] == workflow_id


def test_import_and_transition(client):
    manifest = {
        "manifest_version": "1.0",
        "capability_id": "org.test.api-import",
        "name": "API Import",
        "description": "Imported through the API.",
        "kind": "tool",
        "version": "1.0.0",
        "publisher": "Tests",
        "source": {"type": "internal", "digest": "sha256:api"},
        "protocol": "builtin",
        "operations": [{"name": "run", "input_schema": {}, "output_schema": {}}],
        "permissions": {},
        "resource_limits": {},
        "risk_class": "low",
        "owner": "tests",
        "provenance": {"source_digest": "sha256:api"},
    }
    response = client.post("/api/capabilities/import", json={"manifest": manifest})
    assert response.status_code == 200
    assert response.json()["state"] == "QUARANTINED"


def test_roadmap_endpoints(client):
    assert client.get("/api/roadmap").status_code == 200
    stats = client.get("/api/roadmap/stats").json()
    assert stats["total"] == 119


def test_events_and_audit(client):
    goal = json.loads((ROOT / "examples/goals/normalize-and-count.json").read_text())
    client.post("/api/goals?run=true", json=goal)
    assert client.get("/api/events").status_code == 200
    assert client.get("/api/audit").status_code == 200


def test_dashboard_served(client):
    assert client.get("/").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/styles.css").status_code == 200


def test_unknown_capability_404(client):
    assert client.get("/api/capabilities/org.missing").status_code == 404
