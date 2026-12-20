"""A minimal MCP stdio server for tests: initialize, tools/list, tools/call."""

import json
import sys

TOOLS = [
    {"name": "echo", "description": "Echo the given text back",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "fail", "description": "Always fail",
     "inputSchema": {"type": "object", "properties": {}}},
]


def handle(message):
    if message.get("id") is None:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        reply["result"] = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                           "serverInfo": {"name": "fake", "version": "1.0"}}
    elif method == "tools/list":
        reply["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        if params.get("name") == "echo":
            reply["result"] = {"content": [{"type": "text", "text": f"echo:{params['arguments']['text']}"}]}
        else:
            reply["result"] = {"content": [{"type": "text", "text": "boom"}], "isError": True}
    else:
        reply["error"] = {"code": -32601, "message": f"unknown method {method}"}
    return reply


if __name__ == "__main__":
    for line in sys.stdin:
        if line.strip():
            answer = handle(json.loads(line))
            if answer:
                print(json.dumps(answer), flush=True)
