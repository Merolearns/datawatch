"""Track GZ pins: ops note page extracted, behavior unchanged."""

import subprocess
import sys

import admin_ops
import admin_ops_note
from app import create_app


def test_moved_name_identical():
    assert admin_ops.ops_note is admin_ops_note.ops_note


def test_leaf_imports_without_admin_ops():
    code = (
        "import sys; import admin_ops_note; "
        "assert 'admin_ops' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_ops_note_route_and_total(tmp_path):
    app = create_app(str(tmp_path / "gz.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/admin/ops", ("GET",), "ops_note") in rules
    assert len(rules) == 110
    assert app.view_functions["ops_note"] is admin_ops_note.ops_note


def test_ops_note_refuses_signed_out(tmp_path):
    app = create_app(str(tmp_path / "gz.db"))
    client = app.test_client()
    assert client.get("/admin/ops").status_code == 404
