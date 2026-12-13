"""Tracing, metrics and redacted structured logging.

The architecture requires one trace to link a user goal to its plan, tasks,
capability invocations and results (UAO-DOC-03 section 4.11). This module keeps
that correlation cheap: trace ids are generated at the workflow boundary and
propagated as plain strings.
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from collections import Counter
from typing import Any

_SECRET_PATTERNS = [
    re.compile(r"(?i)(authorization|api[-_]?key|token|secret|password)\s*[:=]\s*\S+"),
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
]


def redact(text: str) -> str:
    """Remove obvious credentials from a log line."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: m.group(0).split(":")[0].split("=")[0] + ":<redacted>", text)
    return text


def new_trace_id() -> str:
    return uuid.uuid4().hex


class Metrics:
    """Process-local counters and gauges exposed at /metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()
        self._gauges: dict[str, float] = {}

    def incr(self, name: str, value: int = 1) -> None:
        with self._lock:
            self._counters[name] += value

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"counters": dict(self._counters), "gauges": dict(self._gauges)}


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger
