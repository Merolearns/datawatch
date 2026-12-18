"""JSON-RPC dispatch for the DataWatch MCP server
(track KU).

Extracted verbatim from mcp_server: the ToolError
exception and the handle() JSON-RPC message dispatch.
mcp_server re-exports both identically; patch
mcp_rpc for leaf-internal calls. Zero-key/BYO-agent
unchanged: no AI provider key is needed or accepted.
"""

import json

from mcp_tools import TOOLS


class ToolError(Exception):
    pass


def handle(server, message):
    """One JSON-RPC message in, one response dict or
    None (notifications) out."""
    method = message.get("method")
    msg_id = message.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "datawatch",
                    "version": "1.0.0",
                },
            },
        }
    if method in ("notifications/initialized", "ping"):
        if msg_id is None:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0", "id": msg_id,
            "result": {"tools": TOOLS},
        }
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            result = server.call(
                params.get("name"),
                params.get("arguments"))
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": json.dumps(result),
                    }],
                    "structuredContent": result,
                    "isError": False,
                },
            }
        except ToolError as exc:
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
        except Exception as exc:  # noqa: BLE001 - deliberate: tool boundary returns error result
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": "Tool failed: "
                        + type(exc).__name__}],
                    "isError": True,
                },
            }
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0", "id": msg_id,
        "error": {"code": -32601,
                  "message": "Method not found: " + str(method)},
    }
