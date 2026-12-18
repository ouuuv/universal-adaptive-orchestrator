"""UAO-P06-111: the operation contract (input_schema / output_schema) is enforced on every execution path.

Paths covered: single-node delegation (DelegationEngine.invoke), distributed worker (Worker._execute), importer
isolation test (Importer.test_in_isolation). For each path a wrong input fails with INVALID_INPUT *before* the
connector is invoked (no side effect), and a successful output that violates output_schema is not accepted.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from uao.distributed import worker as worker_mod
from uao.distributed.worker import Lease, Worker
from uao.errors import ErrorCategory, OutputInvalid, ValidationError
from uao.models import CapabilityManifest, Envelope, GoalRequest, LifecycleState
from uao.seed import BUILTIN_MANIFESTS
from uao.validation import (SchemaUnusable, ValidationEngine, check_operation_input, check_operation_output,
                            schema_errors)

NORMALIZER = "uao.builtin.text-normalizer"


def _manifest(input_schema=None, output_schema=None) -> CapabilityManifest:
    data = json.loads(json.dumps(next(m for m in BUILTIN_MANIFESTS if m["capability_id"] == NORMALIZER)))
    if input_schema is not None:
        data["operations"][0]["input_schema"] = input_schema
    if output_schema is not None:
        data["operations"][0]["output_schema"] = output_schema
    return CapabilityManifest.model_validate(data)


class RecordingConnector:
    def __init__(self, output=None) -> None:
        self.calls: list[tuple] = []
        self.output = {"normalized_text": "a b", "length": 3} if output is None else output

    def invoke(self, operation, payload, ctx):
        self.calls.append((operation, payload))
        return Envelope(task_id=ctx.task_id, capability_id=NORMALIZER, capability_version="1.0.0", status="succeeded",
                        output=self.output)

    def health(self):
        return "healthy"


class RecordingRegistry:
    def __init__(self, connector) -> None:
        self.connector = connector
        self.created: list = []

    def create(self, manifest):
        self.created.append(manifest.capability_id)
        return self.connector


# --------------------------------------------------------------------------- shared helper
@pytest.mark.parametrize("payload,needle", [
    ({}, "'text' is a required property"),                 # missing required field
    ({"text": 5}, "5 is not of type 'string'"),             # wrong type
    ({"text": "x", "lowercase": "yes"}, "lowercase"),       # wrong type of an optional field
])
def test_input_violations_are_invalid_input(payload, needle):
    with pytest.raises(ValidationError) as info:
        check_operation_input(_manifest(), "normalize", payload)
    assert info.value.category is ErrorCategory.INVALID_INPUT
    assert any(needle in e for e in info.value.detail["errors"])


def test_valid_input_passes_and_undeclared_operation_is_left_to_the_connector():
    check_operation_input(_manifest(), "normalize", {"text": "x"})
    check_operation_input(_manifest(), "no-such-op", {})   # connector reports UNSUPPORTED_OPERATION as before


@pytest.mark.parametrize("schema", [{"type": 5}, {"$ref": "#/definitions/missing"}, {"$ref": "#"}])
def test_unusable_input_schema_is_invalid_input_not_a_crash(schema):
    with pytest.raises(ValidationError) as info:
        check_operation_input(_manifest(input_schema=schema), "normalize", {"text": "x"})
    assert "unusable" in info.value.message and info.value.category is ErrorCategory.INVALID_INPUT


def test_unusable_output_schema_rejects_the_output():
    errors = check_operation_output(_manifest(output_schema={"type": 5}), "normalize", {"anything": 1})
    assert errors and "unusable" in errors[0]


def test_remote_ref_is_never_fetched():
    hits: list[str] = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            body = b'{"type": "object"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/s.json"
        with pytest.raises(SchemaUnusable):
            schema_errors({"a": 1}, {"$ref": url})
        with pytest.raises(ValidationError):
            check_operation_input(_manifest(input_schema={"$ref": url}), "normalize", {"text": "x"})
    finally:
        srv.shutdown()
    assert hits == []


def test_validation_engine_no_longer_crashes_on_an_invalid_schema():
    ok, errors = ValidationEngine().validate({}, {"type": 5})
    assert not ok and "unusable" in errors[0]


# --------------------------------------------------------------------------- single-node delegation
def _task_and_workflow(uao, normalize_goal):
    workflow = uao.workflow.run(uao.workflow.submit(normalize_goal).workflow_id)
    task = [t for t in uao.workflow.tasks(workflow.workflow_id) if t.operation == "normalize"][0]
    return task, workflow


def test_delegation_rejects_bad_input_before_the_connector(uao, normalize_goal, monkeypatch):
    task, workflow = _task_and_workflow(uao, normalize_goal)
    conn = RecordingConnector()
    created: list = []
    monkeypatch.setattr(uao.delegation.connectors, "create", lambda m: created.append(m) or conn)
    bad = task.model_copy(update={"input": {"collapse_whitespace": True}, "idempotency_key": "k-bad-input"})
    with pytest.raises(ValidationError) as info:
        uao.delegation.invoke(bad, workflow)
    assert info.value.category is ErrorCategory.INVALID_INPUT
    assert created == [] and conn.calls == []


def test_delegation_bad_input_is_rejected_even_with_a_cached_idempotency_key(uao, normalize_goal):
    task, workflow = _task_and_workflow(uao, normalize_goal)
    uao.delegation.invoke(task, workflow)                       # populates the idempotency cache
    with pytest.raises(ValidationError):
        uao.delegation.invoke(task.model_copy(update={"input": {}}), workflow)


def test_delegation_rejects_output_violating_output_schema(uao, normalize_goal, monkeypatch):
    task, workflow = _task_and_workflow(uao, normalize_goal)
    conn = RecordingConnector(output={"normalized_text": 7})
    monkeypatch.setattr(uao.delegation.connectors, "create", lambda m: conn)
    with pytest.raises(OutputInvalid):
        uao.delegation.invoke(task.model_copy(update={"idempotency_key": "k-bad-output"}), workflow)
    assert len(conn.calls) == 1


def test_workflow_step_with_missing_required_input_fails_as_invalid_input(uao):
    request = GoalRequest(goal="normalize nothing", steps=[{
        "id": "n", "capability": NORMALIZER, "operation": "normalize", "input": {"lowercase": True}}])
    workflow = uao.workflow.run(uao.workflow.submit(request).workflow_id)
    task = [t for t in uao.workflow.tasks(workflow.workflow_id) if t.operation == "normalize"][0]
    assert task.error and task.error.get("category") == ErrorCategory.INVALID_INPUT.value, task.error
    assert task.output is None


# --------------------------------------------------------------------------- distributed worker
def _worker(conn) -> tuple[Worker, list, list]:
    w = Worker.__new__(Worker)
    w.connectors = RecordingRegistry(conn)
    w.node_id = "node-t"
    w.fault = ""
    w.completed = 0
    reports: list = []
    effects: list = []
    w._report = lambda lease, kind, payload, report_id=None: reports.append((kind, payload))

    def effect(lease, action, body):
        effects.append((action, body))
        return {"decision": "proceed"}
    w._effect = effect
    w._should_stop = lambda lease: False
    return w, reports, effects


def _lease(payload, *, idempotent=True, manifest=None) -> Lease:
    m = manifest or _manifest()
    return Lease(item={"dispatch_id": "d1", "task_id": "t1", "workflow_id": "w1", "tenant_id": "acme",
                       "capability_id": NORMALIZER, "operation": "normalize", "input": payload,
                       "idempotency_key": "ik", "idempotent": idempotent, "kind": "execute",
                       "manifest": m.model_dump(mode="json")}, token="tok")


@pytest.mark.parametrize("idempotent", [True, False])
def test_worker_rejects_bad_input_before_effect_ledger_and_connector(idempotent):
    conn = RecordingConnector()
    w, reports, effects = _worker(conn)
    w._execute(_lease({"text": 5}, idempotent=idempotent))
    assert conn.calls == [] and effects == []                     # no ledger entry, no invocation
    assert w.connectors.created == []                              # not even created (PR #53 review LOW-1)
    (kind, body), = reports
    assert kind == "failure" and body["error"]["code"] == "INVALID_INPUT"
    assert body["error"]["retryable"] is False and body["effect_unknown"] is False


def test_worker_accepts_valid_input_and_output():
    conn = RecordingConnector()
    w, reports, _ = _worker(conn)
    w._execute(_lease({"text": "a  b"}))
    assert len(conn.calls) == 1 and reports[-1][0] == "result" and w.completed == 1
    assert w.connectors.created == [NORMALIZER]


@pytest.mark.parametrize("idempotent", [True, False])
def test_worker_applies_output_schema(idempotent):
    conn = RecordingConnector(output={"normalized_text": "x"})      # missing required "length"
    w, reports, effects = _worker(conn)
    w._execute(_lease({"text": "x"}, idempotent=idempotent))
    assert len(conn.calls) == 1
    kind, body = reports[-1]
    assert kind == "failure" and body["error"]["code"] == "OUTPUT_INVALID" and body["error"]["retryable"] is False
    assert w.completed == 0
    if not idempotent:                                             # the effect happened and is recorded as such
        assert [a for a, _ in effects] == ["begin", "finish"] and effects[-1][1]["outcome"] == "applied"
        assert body["effect_unknown"] is False


def test_worker_ledger_replay_is_held_to_the_output_schema():
    conn = RecordingConnector()
    w, reports, _ = _worker(conn)
    w._effect = lambda lease, action, body: {"decision": "already_applied", "result": {"normalized_text": 1}}
    w._execute(_lease({"text": "x"}, idempotent=False))
    assert conn.calls == [] and reports[-1][1]["error"]["code"] == "OUTPUT_INVALID"


def test_worker_module_imports_the_shared_contract_checks():
    # mutation guard: removing the call sites would leave these names unused in the worker module
    assert worker_mod.check_operation_input is check_operation_input
    assert worker_mod.check_operation_output is check_operation_output


# --------------------------------------------------------------------------- importer isolation test
def _quarantined(uao, tmp_path, input_schema, output_schema):
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "tool.py").write_text("import json,sys\nreq=json.load(sys.stdin)\n"
                                  "print(json.dumps({'output': {'echo': req['input']}}))\n")
    (root / "capability-manifest.json").write_text(json.dumps({
        "manifest_version": "1.0", "capability_id": "org.test.contract", "name": "Contract",
        "description": "contract test tool", "kind": "tool", "version": "0.1.0", "publisher": "third-party",
        "source": {"type": "file", "digest": "sha256:contract"}, "protocol": "process-json-stdio",
        "entrypoint": {"command": ["python3", "tool.py"]},
        "operations": [{"name": "run", "input_schema": input_schema, "output_schema": output_schema}],
        "permissions": {"network": "deny"}, "resource_limits": {"cpu_seconds": 5, "memory_mb": 256},
        "risk_class": "unassessed", "owner": "third-party", "provenance": {"source_digest": "sha256:contract"}}))
    imp = uao.importer.import_path(root, actor="tester")["import_id"]
    uao.registry.transition("org.test.contract", LifecycleState.INSPECTED, actor="reviewer")
    return imp


def test_isolation_test_rejects_bad_input_without_starting_the_process(uao, tmp_path, monkeypatch):
    from uao.connectors.process import ProcessConnector
    calls: list = []
    monkeypatch.setattr(ProcessConnector, "invoke", lambda self, *a, **k: calls.append(a))
    imp = _quarantined(uao, tmp_path, {"type": "object", "required": ["x"]}, {})
    result = uao.importer.test_in_isolation(imp, "run", {"y": 1}, actor="tester")
    assert result["status"] == "failed" and result["category"] == "INVALID_INPUT"
    assert result["state"] == "INSPECTED" and calls == []


def test_isolation_test_rejects_output_violating_output_schema(uao, tmp_path, monkeypatch):
    from uao.connectors.process import ProcessConnector
    monkeypatch.setattr(ProcessConnector, "invoke", lambda self, op, payload, ctx: Envelope(
        task_id=ctx.task_id, capability_id="org.test.contract", capability_version="0.1.0", status="succeeded",
        output={"echo": payload}))
    imp = _quarantined(uao, tmp_path, {}, {"type": "object", "required": ["result"]})
    result = uao.importer.test_in_isolation(imp, "run", {"x": 1}, actor="tester")
    assert result["status"] == "failed" and result["category"] == "OUTPUT_INVALID"
    assert result["state"] == "INSPECTED"
