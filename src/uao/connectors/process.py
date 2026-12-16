"""Local process connector (process-json-stdio).

Runs a declared command with a JSON request on stdin and expects a JSON
response on stdout. The process gets a scratch working directory, a minimal
environment and a hard timeout; it never inherits the orchestrator's secrets
(UAO-DOC-04 section 3, UAO-DOC-05 section 6).
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from typing import Any

from ..errors import ConnectorError, ErrorCategory, TimeoutError_
from ..models import Envelope
from ..observability import redact
from .base import Connector, InvocationContext


SANDBOX_MIN_MEMORY_MB = 64


def sandbox_memory_mb(limits: dict | None, resources: dict | None) -> int:
    """Address-space cap for a sandboxed run (UAO-P06-103 / ADR-0029).

    The manifest's ``resource_limits.memory_mb`` (default 512) is the ceiling. A task that declared
    ``resources.memory_mb`` (and was scheduled against that reservation) is capped at the smaller
    of the two, so the reservation is also an OS limit. The floor is 64 MB. Malformed values
    fall back to the manifest value, never above it.
    """
    try:
        cap = int((limits or {}).get("memory_mb", 512))
    except (TypeError, ValueError):
        cap = 512
    declared = (resources or {}).get("memory_mb")
    if isinstance(declared, (int, float)) and not isinstance(declared, bool) and declared > 0:
        cap = min(cap, int(declared))
    return max(SANDBOX_MIN_MEMORY_MB, cap)


class ProcessConnector(Connector):
    protocol = "process-json-stdio"

    def _command(self) -> list[str]:
        entrypoint = self.manifest.entrypoint or {}
        command = entrypoint.get("command")
        if not command:
            raise ConnectorError(
                "process connector requires entrypoint.command",
                category=ErrorCategory.PERMANENT_FAILURE,
            )
        return self.resolve_command(list(command))

    def validate_config(self) -> list[str]:
        problems = []
        if not (self.manifest.entrypoint or {}).get("command"):
            problems.append("entrypoint.command is required")
        return problems

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        command = self._command()
        request = {
            "operation": operation,
            "input": payload,
            "context": {
                "task_id": context.task_id,
                "workflow_id": context.workflow_id,
                "trace_id": context.trace_id,
                "idempotency_key": context.idempotency_key,
            },
        }
        timeout = min(
            context.timeout_seconds,
            next(
                (op.timeout_seconds for op in self.manifest.operations if op.name == operation),
                context.timeout_seconds,
            )
            or context.timeout_seconds,
        )
        if self._sandbox_required():
            return self._invoke_sandboxed(command, request, timeout, operation,
                                          resources=(context.metadata or {}).get("resources"))
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="uao-proc-") as workdir:
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": workdir,
                "LANG": "C.UTF-8",
                "PYTHONIOENCODING": "utf-8",
            }
            try:
                proc = subprocess.run(
                    command,
                    input=json.dumps(request),
                    text=True,
                    capture_output=True,
                    timeout=timeout,
                    cwd=workdir,
                    env=env,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError_(f"process timed out after {timeout}s") from exc
            except OSError as exc:
                raise ConnectorError(
                    f"failed to start process: {exc}",
                    category=ErrorCategory.PERMANENT_FAILURE,
                ) from exc

        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        self._usage = {"duration_ms": elapsed_ms, "calls": 1}
        if proc.returncode != 0:
            raise ConnectorError(
                f"process exited {proc.returncode}",
                category=ErrorCategory.PERMANENT_FAILURE,
                detail={"stderr": redact(proc.stderr[-2000:])},
            )
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise ConnectorError(
                "process returned non-JSON output",
                category=ErrorCategory.OUTPUT_INVALID,
                detail={"stdout": redact(proc.stdout[:500])},
            ) from exc
        output = data.get("output", data) if isinstance(data, dict) else data
        return self._envelope(
            status="succeeded",
            output=output,
            usage=self._usage,
            provenance={"operation": operation, "exit_code": proc.returncode},
        )

    # ------------------------------------------------------------------ sandbox (ADR-0021)
    def _sandbox_required(self) -> bool:
        return (os.environ.get("UAO_PROCESS_SANDBOX") == "1"
                or bool((self.manifest.permissions or {}).get("sandbox")))

    def _invoke_sandboxed(self, command: list[str], request: dict[str, Any], timeout: float,
                          operation: str, resources: dict | None = None) -> Envelope:
        from ..security.sandbox import SandboxPolicy, SandboxUnavailable, run_sandboxed

        perms = self.manifest.permissions or {}
        if perms.get("network") not in (None, "deny", "none"):
            raise ConnectorError(
                "sandboxed process connectors have no network; declare permissions.network: deny "
                "or use an HTTP connector with the egress guard",
                category=ErrorCategory.SECURITY_BLOCK)
        limits = self.manifest.resource_limits or {}
        ro_paths = sorted({os.path.dirname(a) for a in command[1:]
                           if isinstance(a, str) and os.path.isabs(a) and os.path.isfile(a)})
        ro_paths += [p for p in (perms.get("filesystem") or []) if isinstance(p, str) and os.path.isabs(p)]
        policy = SandboxPolicy(
            cpu_seconds=int(limits.get("cpu_seconds", 10)),
            memory_mb=sandbox_memory_mb(limits, resources),
            wall_timeout_seconds=float(timeout),
            ro_paths=ro_paths)
        try:
            res = run_sandboxed(command, stdin=json.dumps(request), policy=policy)
        except SandboxUnavailable as exc:
            raise ConnectorError(str(exc), category=ErrorCategory.SECURITY_BLOCK) from exc
        self._usage = {"duration_ms": res.duration_ms, "calls": 1}
        if res.timed_out:
            raise TimeoutError_(f"sandboxed process timed out after {timeout}s")
        if res.returncode != 0:
            raise ConnectorError(
                f"sandboxed process exited {res.returncode}"
                + (f" (signal {res.killed_by_signal})" if res.killed_by_signal else ""),
                category=ErrorCategory.PERMANENT_FAILURE,
                detail={"stderr": redact(res.stderr[-2000:]), "isolation": res.isolation})
        try:
            data = json.loads(res.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise ConnectorError("process returned non-JSON output", category=ErrorCategory.OUTPUT_INVALID,
                                 detail={"stdout": redact(res.stdout[:500])}) from exc
        output = data.get("output", data) if isinstance(data, dict) else data
        return self._envelope(status="succeeded", output=output, usage=self._usage,
                              provenance={"operation": operation, "exit_code": 0, "isolation": res.isolation})

    def health(self) -> str:
        healthcheck = self.manifest.healthcheck or {}
        command = healthcheck.get("command")
        if not command:
            return "unknown"
        try:
            proc = subprocess.run(
                list(command), capture_output=True, timeout=10, check=False
            )
            return "healthy" if proc.returncode == 0 else "unhealthy"
        except (OSError, subprocess.TimeoutExpired):
            return "unhealthy"
