"""Track VK pins: the fallback reset history page body
lives in support_fallback_history; the registered view
stays in support_fallback as a thin _admin_required
wrapper under the original name, because pre-existing
pins hold the view's module home on support_fallback.

Pins: identity at every re-export hop, module homes,
leaf isolation and both import orders in subprocesses,
pickle by the leaf path at protocol 2 and by the old
view path, wrapper delegation through the leaf module
object, collaborator patch governance through
support_fallback, an end-to-end history round trip, the
cursor clamp notices, the admin gate, and the route map.
"""

import dis
import os
import pickle
import sqlite3
import subprocess
import sys

import pytest

import pilot
import support_fallback
import support_fallback_history
import support_inbox


@pytest.fixture()
def app_ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    db_path = str(tmp_path / "vk.db")
    from app import create_app
    import store
    import support_schema

    app = create_app(db_path)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    store.init_db(db_path)
    conn = support_schema._connect(db_path)
    conn.commit()
    conn.close()
    admin_id = store.create_user(
        db_path, "vkadmin", "hash", "vkadmin@example.com")
    plain_id = store.create_user(
        db_path, "vkplain", "hash", "vkplain@example.com")
    raw = sqlite3.connect(db_path)
    raw.execute("UPDATE users SET is_admin = 1 WHERE id = ?",
                (admin_id,))
    raw.commit()
    raw.close()

    def login(user_id):
        user = store.get_user_by_id(db_path, user_id)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["user_id"] = user["id"]
            sess["username"] = user["username"]
            sess["session_version"] = user["session_version"]
            sess["session_epoch"] = user["session_epoch"]
            sess["user_created_at"] = user["created_at"]
        return client

    return {
        "app": app,
        "db_path": db_path,
        "admin": login(admin_id),
        "plain": login(plain_id),
        "anon": app.test_client(),
    }


def _set_counter(db_path, total):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO support_source_fallback_counter"
        " (id, total, last_at) VALUES"
        " (1, ?, '2026-01-01T00:00:00')"
        " ON CONFLICT(id) DO UPDATE SET"
        " total = excluded.total,"
        " last_at = excluded.last_at", (total,))
    conn.commit()
    conn.close()


def _audit_rows(db_path):
    conn = sqlite3.connect(db_path)
    count = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE"
        " event_type = 'support_source_fallback_reset'"
    ).fetchone()[0]
    conn.close()
    return count


def test_view_identity_chain(app_ctx):
    view = support_fallback.admin_support_source_fallback_resets
    assert support_inbox.admin_support_source_fallback_resets is view
    assert pilot.admin_support_source_fallback_resets is view
    rules = {r.endpoint: r for r in
             app_ctx["app"].url_map.iter_rules()}
    rule = rules["pilot.admin_support_source_fallback_resets"]
    assert app_ctx["app"].view_functions[rule.endpoint] is view


def test_view_module_home_and_name():
    view = support_fallback.admin_support_source_fallback_resets
    assert view.__module__ == "support_fallback"
    assert view.__name__ == "admin_support_source_fallback_resets"
    reset = support_fallback.admin_support_source_fallback_reset
    assert reset.__module__ == "support_fallback"


def test_leaf_module_home():
    fn = support_fallback_history.fallback_resets_page
    assert fn.__module__ == "support_fallback_history"
    assert fn.__name__ == "fallback_resets_page"


def test_leaf_resolves_through_resident_module_object():
    names = {ins.argval for ins in
             dis.get_instructions(
                 support_fallback_history.fallback_resets_page)
             if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME")}
    assert "_support_fallback_module" in names
    assert support_fallback_history._support_fallback_module \
        is support_fallback


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import support_fallback_history\n"
        "assert 'support_fallback' in sys.modules\n"
        "assert 'app' not in sys.modules\n"
        "assert 'pilot' not in sys.modules\n"
        "print('ok')\n")
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, cwd=os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout


def test_both_import_orders_subprocess():
    root = os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))
    for first in ("support_fallback", "support_fallback_history"):
        second = ("support_fallback_history"
                  if first == "support_fallback"
                  else "support_fallback")
        code = (
            "import %s\nimport %s\n"
            "import support_fallback as sf\n"
            "import support_fallback_history as sfh\n"
            "assert sfh.fallback_resets_page.__module__ =="
            " 'support_fallback_history'\n"
            "assert sf.admin_support_source_fallback_resets"
            ".__module__ == 'support_fallback'\n"
            "print('ok')\n" % (first, second))
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True,
            text=True, cwd=root)
        assert out.returncode == 0, out.stderr
        assert "ok" in out.stdout


def test_pickle_leaf_path_protocol2():
    fn = support_fallback_history.fallback_resets_page
    blob = pickle.dumps(fn, protocol=2)
    assert pickle.loads(blob) is fn


def test_pickle_view_old_path_protocol2():
    view = support_fallback.admin_support_source_fallback_resets
    blob = pickle.dumps(view, protocol=2)
    assert pickle.loads(blob) is view


def test_wrapper_delegates_through_leaf(app_ctx, monkeypatch):
    monkeypatch.setattr(
        support_fallback_history, "fallback_resets_page",
        lambda: "vk-sentinel-page")
    resp = app_ctx["admin"].get(
        "/admin/support/source-fallback-resets")
    assert resp.status_code == 200
    assert resp.get_data(as_text=True) == "vk-sentinel-page"


def test_page_size_patch_on_resident_governs_leaf(
        app_ctx, monkeypatch):
    for total in (11, 22, 33):
        _set_counter(app_ctx["db_path"], total)
        app_ctx["admin"].post(
            "/admin/support/source-fallback-reset")
    monkeypatch.setattr(
        support_fallback, "RESET_HISTORY_PAGE_SIZE", 2)
    body = app_ctx["admin"].get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "before=" in body


def test_history_round_trip(app_ctx):
    _set_counter(app_ctx["db_path"], 7)
    resp = app_ctx["admin"].post(
        "/admin/support/source-fallback-reset")
    assert resp.status_code == 302
    _set_counter(app_ctx["db_path"], 9)
    app_ctx["admin"].post("/admin/support/source-fallback-reset")
    assert _audit_rows(app_ctx["db_path"]) == 2
    # A reset at zero is a no-op with no audit entry.
    app_ctx["admin"].post("/admin/support/source-fallback-reset")
    assert _audit_rows(app_ctx["db_path"]) == 2
    body = app_ctx["admin"].get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "vkadmin" in body
    assert ">9<" in body or "9" in body


def test_cursor_clamp_notices(app_ctx):
    _set_counter(app_ctx["db_path"], 3)
    app_ctx["admin"].post("/admin/support/source-fallback-reset")
    body = app_ctx["admin"].get(
        "/admin/support/source-fallback-resets?before=5&after=5"
    ).get_data(as_text=True)
    assert "named two directions at once" in body
    body = app_ctx["admin"].get(
        "/admin/support/source-fallback-resets?before=abc"
    ).get_data(as_text=True)
    assert "was not valid" in body


def test_admin_gate(app_ctx):
    assert app_ctx["plain"].get(
        "/admin/support/source-fallback-resets"
    ).status_code == 404
    assert app_ctx["anon"].get(
        "/admin/support/source-fallback-resets"
    ).status_code == 404


def test_route_map(app_ctx):
    rules = list(app_ctx["app"].url_map.iter_rules())
    assert len(rules) == 110
    by_endpoint = {r.endpoint: r for r in rules}
    page = by_endpoint[
        "pilot.admin_support_source_fallback_resets"]
    assert str(page) == "/admin/support/source-fallback-resets"
    assert "GET" in page.methods
    reset = by_endpoint[
        "pilot.admin_support_source_fallback_reset"]
    assert str(reset) == "/admin/support/source-fallback-reset"
    assert "POST" in reset.methods
