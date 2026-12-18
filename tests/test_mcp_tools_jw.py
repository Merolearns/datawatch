"""Track JW pins: MCP tool catalog extracted to mcp_tools."""

import subprocess
import sys

import mcp_server
import mcp_tools

NAMES = [
    "MAX_INGEST_BYTES", "VIOLATION_LIMIT", "SHARE_EXPIRY_DAYS",
    "TOOLS", "WRITE_TOOLS", "MAX_CALLS_PER_MINUTE",
]


def test_identity_and_values():
    for name in NAMES:
        assert getattr(mcp_server, name) is getattr(mcp_tools, name)
    assert mcp_tools.MAX_INGEST_BYTES == 5 * 1024 * 1024
    assert mcp_tools.SHARE_EXPIRY_DAYS == (1, 7, 30, 90)
    assert mcp_tools.WRITE_TOOLS == {
        "create_share_link", "ingest_delivery"}
    assert mcp_tools.MAX_CALLS_PER_MINUTE == 60


def test_leaf_imports_without_server():
    code = (
        "import sys; import mcp_tools; "
        "assert 'mcp_server' not in sys.modules; "
        "assert 'store' not in sys.modules; "
        "print(len(mcp_tools.TOOLS))")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "5"


def test_catalog_round_trip():
    names = [t["name"] for t in mcp_tools.TOOLS]
    assert names == [
        "check_file", "list_datasets", "get_run",
        "create_share_link", "ingest_delivery"]
    for tool in mcp_tools.TOOLS:
        assert tool["inputSchema"]["type"] == "object"
    assert len(set(names)) == len(names)
    assert mcp_tools.WRITE_TOOLS <= set(names)
    import json
    json.dumps(mcp_tools.TOOLS)
    server = mcp_server.DataWatchMCP("unused.db", "")
    listed = mcp_server.handle(
        server, {"method": "tools/list", "id": 1})
    assert listed["result"]["tools"] is mcp_tools.TOOLS


def test_write_gate_round_trip():
    server = mcp_server.DataWatchMCP("unused.db", "key")
    try:
        server.call("ingest_delivery", {})
        raise AssertionError("write gate did not fire")
    except mcp_server.ToolError as exc:
        assert "Write tools are off" in str(exc)
