"""Track LO pins: ops retry form extracted, behavior unchanged."""

import subprocess
import sys

import admin_ops
import admin_ops_actions
import admin_ops_reauth
import admin_ops_retry_form
from app import create_app


def test_moved_name_identical():
    assert admin_ops_retry_form._ops_retry_form is \
        admin_ops_reauth._ops_retry_form
    assert admin_ops_actions._ops_retry_form is \
        admin_ops_retry_form._ops_retry_form
    assert admin_ops._ops_retry_form is \
        admin_ops_retry_form._ops_retry_form


def test_leaf_imports_without_admin_ops():
    code = (
        "import sys; import admin_ops_retry_form; "
        "assert 'admin_ops' not in sys.modules; "
        "assert 'admin_ops_actions' not in sys.modules; "
        "assert 'admin_ops_reauth' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_retry_form_round_trip(tmp_path):
    app = create_app(str(tmp_path / "lo.db"))
    with app.test_request_context(
            "/admin/ops/snooze", method="POST",
            data={"days": "7"}):
        form = admin_ops_retry_form._ops_retry_form("snooze")
        assert 'action="/admin/ops/snooze"' in form
        assert 'value="7" checked' in form
        assert 'name="password"' in form
        assert "disabled" not in form
    with app.test_request_context(
            "/admin/ops/reset-mail-circuit", method="POST",
            data={}):
        locked = admin_ops_retry_form._ops_retry_form(
            "reset_mail_circuit", locked=True)
        assert 'action="/admin/ops/reset-mail-circuit"' in locked
        assert "Reset mail pause" in locked
        assert "disabled" in locked


def test_retry_form_keeps_correction_values_escaped(tmp_path):
    app = create_app(str(tmp_path / "lo.db"))
    with app.test_request_context(
            "/admin/ops/correct-since", method="POST",
            data={"corrected_since": "2026-01-02",
                  "reason": 'bad <date> & "quote"'}):
        form = admin_ops_retry_form._ops_retry_form("correct_since")
        assert 'action="/admin/ops/correct-since"' in form
        assert 'value="2026-01-02"' in form
        assert "<date>" not in form
        assert "&lt;date&gt;" in form
        assert "Save correction" in form
