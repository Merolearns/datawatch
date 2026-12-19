"""Track LT pins: fallback reset/history split from support_inbox."""

import sqlite3
import subprocess
import sys

import events
import support_fallback
import support_inbox
import support_routes
from app import create_app

MOVED = [
    "admin_support_source_fallback_reset",
    "admin_support_source_fallback_resets",
]

FALLBACK_ROUTES = {
    ("/admin/support/source-fallback-reset", ("POST",),
     "pilot.admin_support_source_fallback_reset"),
    ("/admin/support/source-fallback-resets", ("GET",),
     "pilot.admin_support_source_fallback_resets"),
}


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(support_inbox, name) is getattr(
            support_fallback, name), name
        assert getattr(support_routes, name) is getattr(
            support_fallback, name), name


def test_leaf_imports_without_support_inbox():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; import support_fallback; "
         "assert 'support_inbox' not in sys.modules"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_fallback_routes_preserved_and_views_from_leaf(tmp_path):
    app = create_app(str(tmp_path / "lt.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert FALLBACK_ROUTES <= rules
    assert len(list(app.url_map.iter_rules())) == 110
    for _, _, endpoint in FALLBACK_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "support_fallback", endpoint


def test_reset_round_trip_and_signed_out_refusal(tmp_path):
    db = str(tmp_path / "lt.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    resp = client.post("/admin/support/source-fallback-reset")
    assert resp.status_code in (302, 404)
    resp = client.post(
        "/register",
        data={"username": "tester", "password": "password123"},
        follow_redirects=True)
    assert resp.status_code == 200
    events.main(["set-admin", "--db", db, "--username", "tester"])
    import pilot
    conn = pilot._connect(db)
    conn.execute(
        "INSERT INTO support_source_fallback_counter"
        " (id, total, last_at) VALUES (1, 7,"
        " '2026-12-19T00:00:00+00:00')"
        " ON CONFLICT(id) DO UPDATE SET"
        " total = excluded.total,"
        " last_at = excluded.last_at")
    conn.commit()
    conn.close()
    resp = client.post("/admin/support/source-fallback-reset",
                       follow_redirects=True)
    assert resp.status_code == 200
    with sqlite3.connect(db) as conn:
        total = conn.execute(
            "SELECT total FROM"
            " support_source_fallback_counter WHERE id=1"
        ).fetchone()[0]
        audits = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE"
            " event_type = 'support_source_fallback_reset'"
        ).fetchone()[0]
    assert total == 0
    assert audits == 1
    # A second reset at zero is a no-op with no new audit row.
    client.post("/admin/support/source-fallback-reset",
                follow_redirects=True)
    with sqlite3.connect(db) as conn:
        audits = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE"
            " event_type = 'support_source_fallback_reset'"
        ).fetchone()[0]
    assert audits == 1
    resp = client.get("/admin/support/source-fallback-resets")
    assert resp.status_code == 200
    assert "clearing a count of 7" in resp.get_data(as_text=True)
