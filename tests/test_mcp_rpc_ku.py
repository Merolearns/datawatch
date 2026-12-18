"""Track KU pins: MCP JSON-RPC dispatch extracted to mcp_rpc."""

import subprocess
import sys

import mcp_rpc
import mcp_server
import mcp_tools


def test_identity():
    assert mcp_server.ToolError is mcp_rpc.ToolError
    assert mcp_server.handle is mcp_rpc.handle
    assert mcp_rpc.TOOLS is mcp_tools.TOOLS
    assert issubclass(mcp_rpc.ToolError, Exception)


def test_leaf_imports_without_server():
    code = (
        "import sys; import mcp_rpc; "
        "assert 'mcp_server' not in sys.modules; "
        "assert 'store' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print(mcp_rpc.handle(None, "
        "{'method': 'ping', 'id': 3})['id'])")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "3"


def test_handle_round_trip():
    server = mcp_server.DataWatchMCP("unused.db", "")
    init = mcp_rpc.handle(
        server, {"method": "initialize", "id": 1})
    assert init["result"]["serverInfo"]["name"] == "datawatch"
    assert mcp_rpc.handle(
        server, {"method": "notifications/initialized"}) is None
    listed = mcp_rpc.handle(
        server, {"method": "tools/list", "id": 2})
    assert listed["result"]["tools"] is mcp_tools.TOOLS
    missing = mcp_rpc.handle(
        server, {"method": "nope", "id": 4})
    assert missing["error"]["code"] == -32601
    assert mcp_rpc.handle(server, {"method": "nope"}) is None


def test_tool_error_round_trip():
    server = mcp_server.DataWatchMCP("unused.db", "key")
    out = mcp_rpc.handle(server, {
        "method": "tools/call", "id": 5,
        "params": {"name": "ingest_delivery", "arguments": {}}})
    assert out["result"]["isError"] is True
    assert "Write tools are off" in \
        out["result"]["content"][0]["text"]
    try:
        server.call("no_such_tool", {})
        raise AssertionError("unknown tool did not raise")
    except mcp_rpc.ToolError as exc:
        assert "Unknown tool" in str(exc)
