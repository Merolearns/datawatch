"""Track JX pins: ops re-auth gate extracted, behavior unchanged."""

import subprocess
import sys

import admin_ops
import admin_ops_actions
import admin_ops_reauth
import auth
import store
from app import create_app

MOVED = ("_ops_reauth", "_ops_retry_form")


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(admin_ops_reauth, name) is getattr(
            admin_ops_actions, name)
        assert getattr(admin_ops, name) is getattr(
            admin_ops_reauth, name)


def test_leaf_imports_without_admin_ops():
    code = (
        "import sys; import admin_ops_reauth; "
        "assert 'admin_ops' not in sys.modules; "
        "assert 'admin_ops_actions' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_retry_form_round_trip(tmp_path):
    app = create_app(str(tmp_path / "jx.db"))
    with app.test_request_context(
            "/admin/ops/snooze", method="POST",
            data={"days": "3"}):
        form = admin_ops_reauth._ops_retry_form("snooze")
        assert 'action="/admin/ops/snooze"' in form
        assert 'value="3" checked' in form
        locked = admin_ops_reauth._ops_retry_form(
            "reset_mail_circuit", locked=True)
        assert "disabled" in locked
        assert "Reset mail pause" in locked


def test_reauth_wrong_then_right_password(tmp_path):
    db = str(tmp_path / "jx.db")
    app = create_app(db)
    app.test_client().get("/healthz")
    store.create_user(db, "jxadmin", auth.hash_password("right-pass"))
    user = store.get_user(db, "jxadmin")
    with app.test_request_context(
            "/admin/ops/snooze", method="POST",
            data={"password": "wrong-pass"}):
        refused = admin_ops_reauth._ops_reauth(user, "snooze")
        assert refused.status_code == 403
        assert b"did not match" in refused.data
    with app.test_request_context(
            "/admin/ops/snooze", method="POST",
            data={"password": "right-pass"}):
        assert admin_ops_reauth._ops_reauth(user, "snooze") is None
