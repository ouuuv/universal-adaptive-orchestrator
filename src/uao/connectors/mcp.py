"""MCP connector (Model Context Protocol, JSON-RPC over stdio).

Speaks the MCP handshake (``initialize`` -> ``notifications/initialized``) and
calls tools with ``tools/call``. The server runs as a child process with a
minimal environment, mirroring the isolation rules for local processes.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from typing import Any

from ..errors import ConnectorError, ErrorCategory, TimeoutError_
from ..models import Envelope
from .base import Connector, InvocationContext

PROTOCOL_VERSION = "2025-11-25"


class _StdioRpc:
    def __init__(self, command: list[str], env: dict[str, str], cwd: str) -> None:
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
            cwd=cwd,
        )
        self._queue: queue.Queue[dict] = queue.Queue()
        self._id = 0
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._queue.put(json.loads(line))
            except json.JSONDecodeError:
                continue

    def send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def notify(self, method: str, params: dict | None = None) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: dict | None, timeout: float) -> dict:
        self._id += 1
        request_id = self._id
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                message = self._queue.get(timeout=max(0.01, deadline - time.time()))
            except queue.Empty:
                break
            if message.get("id") == request_id:
                return message
        raise TimeoutError_(f"MCP request {method} timed out")

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


class McpConnector(Connector):
    protocol = "mcp"

    def _command(self) -> list[str]:
        command = (self.manifest.entrypoint or {}).get("command")
        if not command:
            raise ConnectorError(
                "MCP connector requires entrypoint.command",
                category=ErrorCategory.PERMANENT_FAILURE,
            )
        return self.resolve_command(list(command))

    def _session(self, workdir: str) -> _StdioRpc:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": workdir,
            "LANG": "C.UTF-8",
        }
        rpc = _StdioRpc(self._command(), env, workdir)
        init = rpc.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "uao", "version": "0.1.0"},
            },
            timeout=10,
        )
        if "error" in init:
            rpc.close()
            raise ConnectorError(
                f"MCP initialize failed: {init['error']}",
                category=ErrorCategory.PERMANENT_FAILURE,
            )
        rpc.notify("notifications/initialized")
        return rpc

    def invoke(
        self, operation: str, payload: dict[str, Any], context: InvocationContext
    ) -> Envelope:
        with tempfile.TemporaryDirectory(prefix="uao-mcp-") as workdir:
            rpc = self._session(workdir)
            try:
                response = rpc.request(
                    "tools/call",
                    {"name": operation, "arguments": payload},
                    timeout=context.timeout_seconds,
                )
            finally:
                rpc.close()
        if "error" in response:
            raise ConnectorError(
                f"MCP tool error: {response['error']}",
                category=ErrorCategory.PERMANENT_FAILURE,
            )
        result = response.get("result", {})
        output = self._extract(result)
        return self._envelope(
            status="succeeded",
            output=output,
            usage={"calls": 1},
            provenance={"operation": operation, "protocol_version": PROTOCOL_VERSION},
        )

    @staticmethod
    def _extract(result: dict[str, Any]) -> Any:
        if "structuredContent" in result:
            return result["structuredContent"]
        content = result.get("content")
        if isinstance(content, list):
            texts = [item.get("text", "") for item in content if item.get("type") == "text"]
            joined = "\n".join(texts)
            try:
                return json.loads(joined)
            except (json.JSONDecodeError, TypeError):
                return {"text": joined}
        return result

    def health(self) -> str:
        try:
            with tempfile.TemporaryDirectory(prefix="uao-mcp-") as workdir:
                rpc = self._session(workdir)
                try:
                    rpc.request("tools/list", {}, timeout=10)
                finally:
                    rpc.close()
            return "healthy"
        except Exception:
            return "unhealthy"
