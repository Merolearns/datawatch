"""Track GJ pins: ops POST actions extracted, behavior unchanged."""

import subprocess
import sys

import admin_ops
import admin_ops_actions
from app import create_app

MOVED = ("_ops_admin", "_ops_reauth", "_ops_retry_form",
         "ops_correct_since", "ops_reset_mail_circuit", "ops_snooze")


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(admin_ops, name) is getattr(
            admin_ops_actions, name)


def test_leaf_imports_without_admin_ops():
    code = (
        "import sys; import admin_ops_actions; "
        "assert 'admin_ops' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_ops_action_routes_and_total(tmp_path):
    app = create_app(str(tmp_path / "gj.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/admin/ops/snooze", ("POST",), "ops_snooze") in rules
    assert ("/admin/ops/correct-since", ("POST",),
            "ops_correct_since") in rules
    assert ("/admin/ops/reset-mail-circuit", ("POST",),
            "ops_reset_mail_circuit") in rules
    assert len(list(app.url_map.iter_rules())) == 110


def test_signed_out_ops_actions_refused(tmp_path):
    app = create_app(str(tmp_path / "gj.db"))
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    for path in ("/admin/ops/snooze", "/admin/ops/correct-since",
                 "/admin/ops/reset-mail-circuit"):
        assert client.post(path).status_code == 404
    assert client.get("/admin/ops").status_code == 404
