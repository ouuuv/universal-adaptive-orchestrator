#!/usr/bin/env python3
"""Reference process-json-stdio tool.

Reads one JSON request from stdin and writes one JSON response to stdout.
Used by examples/capabilities/process-echo.yaml and the connector tests.
"""

import json
import sys


def main() -> int:
    try:
        request = json.load(sys.stdin)
    except json.JSONDecodeError:
        json.dump({"error": "invalid JSON request"}, sys.stdout)
        return 1
    operation = request.get("operation")
    payload = request.get("input", {})
    if operation == "echo":
        output = {"echo": payload}
    elif operation == "upper":
        output = {"text": str(payload.get("text", "")).upper()}
    else:
        json.dump({"error": f"unsupported operation: {operation}"}, sys.stdout)
        return 2
    json.dump({"output": output}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
