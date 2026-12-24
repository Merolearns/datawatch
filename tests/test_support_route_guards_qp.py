"""Track QP pins: support route access guards in their leaf.

The database path helper and the login/admin guard
decorators moved from support_routes.py into
support_route_guards.py. These pins hold the re-export
identity chain, the leaf isolation, the pickle paths, and
the guard behavior: anonymous visitors are redirected to
the login page (keeping the destination on GET), signed-in
users pass through, and non-admins get a 404 from the
admin guard while admins pass through.
"""

import pickle
import subprocess
import sys

import pytest
from flask import Flask, session
from werkzeug.exceptions import NotFound

import dbconn
import pilot
import store
import support_route_guards
import support_routes
from support_route_guards import _admin_required, _db, _login_required

MOVED = ("_db", "_login_required", "_admin_required")


def test_reexport_identity_across_chain():
    for name in MOVED:
        leaf_obj = getattr(support_route_guards, name)
        assert getattr(support_routes, name) is leaf_obj
        assert getattr(pilot, name) is leaf_obj


def test_module_home_is_leaf():
    for name in MOVED:
        assert getattr(support_route_guards, name).__module__ == (
            "support_route_guards")


def test_leaf_isolation_subprocess():
    code = (
        "import support_route_guards, sys; "
        "assert 'support_routes' not in sys.modules; "
        "assert 'pilot' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in MOVED:
        obj = getattr(support_route_guards, name)
        assert pickle.loads(pickle.dumps(obj)) is obj


def test_pickle_old_path_resolves_through_reexport():
    for name in MOVED:
        payload = ("csupport_routes\n" + name + "\n.").encode()
        assert pickle.loads(payload) is getattr(
            support_route_guards, name)


def _bare_app(db_path=None):
    app = Flask(__name__)
    app.secret_key = "qp-pin"
    app.config["DB_PATH"] = db_path
    app.add_url_rule("/login", "login", lambda: "login page")
    return app


def test_db_reads_current_app_config(tmp_path):
    app = _bare_app(str(tmp_path / "x.db"))
    with app.app_context():
        assert _db() == str(tmp_path / "x.db")


def test_login_required_get_redirect_keeps_next():
    app = _bare_app()

    @_login_required
    def secret_view():
        return "secret"

    with app.test_request_context("/support?draft=1", method="GET"):
        response = secret_view()
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert "next=" in response.headers["Location"]


def test_login_required_post_redirect_plain():
    app = _bare_app()

    @_login_required
    def secret_view():
        return "secret"

    with app.test_request_context("/support", method="POST"):
        response = secret_view()
    assert response.status_code == 302
    assert "next=" not in response.headers["Location"]


def test_login_required_signed_in_calls_view():
    app = _bare_app()

    @_login_required
    def secret_view():
        return "secret"

    assert secret_view.__name__ == "secret_view"
    with app.test_request_context("/support", method="GET"):
        session["user_id"] = 7
        assert secret_view() == "secret"


def _user_db(tmp_path):
    db_path = str(tmp_path / "users.db")
    store.init_db(db_path)
    plain_id = store.create_user(db_path, "plain", "hash")
    admin_id = store.create_user(db_path, "boss", "hash")
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 WHERE id = ?", (admin_id,))
        conn.commit()
    return db_path, plain_id, admin_id


def test_admin_required_blocks_anonymous_and_non_admin(tmp_path):
    db_path, plain_id, _admin_id = _user_db(tmp_path)
    app = _bare_app(db_path)

    @_admin_required
    def admin_view():
        return "admin"

    with app.test_request_context("/admin/support", method="GET"):
        with pytest.raises(NotFound):
            admin_view()
    with app.test_request_context("/admin/support", method="GET"):
        session["user_id"] = plain_id
        with pytest.raises(NotFound):
            admin_view()


def test_admin_required_allows_admin(tmp_path):
    db_path, _plain_id, admin_id = _user_db(tmp_path)
    app = _bare_app(db_path)

    @_admin_required
    def admin_view():
        return "admin"

    assert admin_view.__name__ == "admin_view"
    with app.test_request_context("/admin/support", method="GET"):
        session["user_id"] = admin_id
        assert admin_view() == "admin"
