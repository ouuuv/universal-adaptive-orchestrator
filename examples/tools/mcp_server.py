#!/usr/bin/env python3
"""Minimal MCP server over stdio for demos and tests.

Implements the handshake and a single ``echo`` tool using newline-delimited
JSON-RPC 2.0. Not a production server; it exists to prove the MCP connector
path end to end.
"""

import json
import sys

PROTOCOL_VERSION = "2025-11-25"


def respond(request_id, result=None, error=None):
    message = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        message["error"] = error
    else:
        message["result"] = result
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = request.get("method")
        request_id = request.get("id")
        if method == "initialize":
            respond(
                request_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "uao-demo-mcp", "version": "0.1.0"},
                },
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            respond(
                request_id,
                {
                    "tools": [
                        {
                            "name": "echo",
                            "description": "Echo the arguments back",
                            "inputSchema": {"type": "object"},
                        }
                    ]
                },
            )
        elif method == "tools/call":
            params = request.get("params", {})
            arguments = params.get("arguments", {})
            respond(
                request_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps({"echo": arguments})}
                    ]
                },
            )
        else:
            respond(request_id, error={"code": -32601, "message": "method not found"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
