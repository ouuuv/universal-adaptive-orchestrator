"""Prometheus text metrics and OTLP/JSON trace export (ADR-0013)."""

from __future__ import annotations

from typing import Any


def _line(name: str, value: float, labels: dict[str, str] | None = None) -> str:
    if labels:
        inner = ",".join(f'{k}="{str(v).replace(chr(34), "")}"' for k, v in sorted(labels.items()))
        return f"{name}{{{inner}}} {value}"
    return f"{name} {value}"


def render_metrics(replica: Any) -> str:
    store = replica.store
    out: list[str] = []
    out.append("# TYPE uao_dispatch_items gauge")
    for r in store.query("SELECT state, pool, COUNT(*) AS n FROM uao_dispatch GROUP BY state, pool"):
        out.append(_line("uao_dispatch_items", int(r["n"]), {"state": r["state"], "pool": r["pool"]}))
    out.append("# TYPE uao_workflows gauge")
    for r in store.query("SELECT status, COUNT(*) AS n FROM uao_workflows GROUP BY status"):
        out.append(_line("uao_workflows", int(r["n"]), {"status": r["status"]}))
    out.append("# TYPE uao_tasks gauge")
    for r in store.query("SELECT status, COUNT(*) AS n FROM uao_tasks GROUP BY status"):
        out.append(_line("uao_tasks", int(r["n"]), {"status": r["status"]}))
    out.append("# TYPE uao_nodes gauge")
    for r in store.query("SELECT status, pool, COUNT(*) AS n FROM uao_nodes GROUP BY status, pool"):
        out.append(_line("uao_nodes", int(r["n"]), {"status": r["status"], "pool": r["pool"]}))
    out.append("# TYPE uao_outbox_pending gauge")
    out.append(_line("uao_outbox_pending", int(store.scalar(
        "SELECT COUNT(*) FROM uao_outbox WHERE published_at IS NULL AND dead=0") or 0)))
    out.append("# TYPE uao_dead_letters gauge")
    out.append(_line("uao_dead_letters", int(store.scalar(
        "SELECT COUNT(*) FROM uao_dead_letters WHERE replayed_at IS NULL") or 0)))
    out.append("# TYPE uao_partitions_owned gauge")
    out.append(_line("uao_partitions_owned", len(replica.coordinator.owned), {"replica": replica.replica_id}))
    for key, value in replica.coordinator.stats.items():
        out.append(f"# TYPE uao_coordinator_{key}_total counter")
        out.append(_line(f"uao_coordinator_{key}_total", value, {"replica": replica.replica_id}))
    return "\n".join(out) + "\n"


def to_otlp(trace: dict) -> dict:
    """Convert a UAO trace to the OTLP/JSON ``ExportTraceServiceRequest`` shape."""
    by_service: dict[str, list[dict]] = {}
    for span in trace["spans"]:
        attrs = [{"key": k, "value": {"stringValue": str(v)}} for k, v in (span.get("attributes") or {}).items()]
        by_service.setdefault(span["service"], []).append({
            "traceId": trace["trace_id"], "spanId": span["span_id"],
            "parentSpanId": span.get("parent_span_id") or "", "name": span["name"], "kind": 1,
            "startTimeUnixNano": str(int(float(span["start_time"]) * 1e9)),
            "endTimeUnixNano": str(int(float(span["end_time"] or span["start_time"]) * 1e9)),
            "attributes": attrs,
            "status": {"code": 1 if span.get("status") == "OK" else 2},
        })
    return {"resourceSpans": [
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": svc}}]},
         "scopeSpans": [{"scope": {"name": "uao"}, "spans": spans}]}
        for svc, spans in by_service.items()
    ]}
