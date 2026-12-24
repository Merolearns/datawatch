"""Track QI pins: MCP read tools extracted to mcp_read_tools.

The three read tool bodies (check_file, list_datasets,
get_run) live in the ReadToolsMixin leaf; DataWatchMCP
inherits them, so dispatch, gates, and results are
unchanged. Written fresh for this track.
"""

import pickle
import subprocess
import sys

import pytest

import mcp_read_tools
import mcp_server
import store


def test_mixin_reexport_identity():
    assert mcp_server.ReadToolsMixin is mcp_read_tools.ReadToolsMixin


def test_tool_methods_resolve_to_leaf():
    for name in ("tool_check_file", "tool_list_datasets",
                 "tool_get_run"):
        assert getattr(mcp_server.DataWatchMCP, name) is \
            getattr(mcp_read_tools.ReadToolsMixin, name)


def test_write_tools_stay_resident():
    for name in ("tool_create_share_link", "tool_ingest_delivery"):
        func = getattr(mcp_server.DataWatchMCP, name)
        assert func.__module__ == "mcp_server"


def test_leaf_does_not_import_mcp_server():
    code = (
        "import sys; import mcp_read_tools; "
        "assert 'mcp_server' not in sys.modules; "
        "print('isolated')")
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True)
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_leaf_pickle_by_leaf_path():
    func = mcp_read_tools.ReadToolsMixin.tool_check_file
    assert pickle.loads(pickle.dumps(func)) is func


def test_old_path_pickle_resolves_through_inheritance():
    # A protocol 4 pickle naming the pre-split path
    # mcp_server.DataWatchMCP.tool_check_file still
    # resolves, because the class inherits the method.
    payload = (
        b"\x80\x04\x8c\x0amcp_server"
        b"\x8c\x1cDataWatchMCP.tool_check_file\x93.")
    func = pickle.loads(payload)
    assert func is mcp_read_tools.ReadToolsMixin.tool_check_file


@pytest.fixture()
def server(tmp_path):
    db = str(tmp_path / "dw.db")
    store.init_db(db)
    user_id = store.create_user(db, "qi-user", "unused-hash")
    store.create_api_key(db, user_id, "qi", "dw-qi-test-key")
    return mcp_server.DataWatchMCP(db, "dw-qi-test-key")


def test_check_file_round_trip(server):
    result = server.call("check_file", {
        "csv_text": "name,amount\nalpha,10\nbeta,20\n"})
    assert result["stored"] is False
    assert result["total_rows"] == 2
    assert result["errors"] == 0
    assert result["passed"] is True


def test_check_file_empty_csv_rejected(server):
    with pytest.raises(mcp_server.ToolError):
        server.call("check_file", {"csv_text": ""})


def test_list_datasets_round_trip(server):
    assert server.call("list_datasets", {}) == {"datasets": []}


def test_get_run_missing_round_trip(server):
    with pytest.raises(mcp_server.ToolError) as exc:
        server.call("get_run", {"run_id": 999})
    assert "Run not found" in str(exc.value)


def test_write_gate_still_applies(server):
    # Read tools moved; the write opt-in gate in call()
    # is resident and still fires first.
    with pytest.raises(mcp_server.ToolError) as exc:
        server.call("ingest_delivery", {"dataset_id": 1})
    assert "Write tools are off" in str(exc.value)
