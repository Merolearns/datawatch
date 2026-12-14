import sqlite3

import pytest

import events
import pilot
import store
from app import create_app


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def register(client, username="tester"):
    resp = client.post(
        "/register",
        data={"username": username, "password": "password123"},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def make_admin(db, username="tester"):
    events.main(["set-admin", "--db", db, "--username", username])


def test_support_requires_login(app_client):
    client, _ = app_client
    resp = client.get("/support")
    assert resp.status_code == 302
    assert "/login" in resp.location


def test_support_lifecycle_and_admin_view(app_client):
    client, db = app_client
    register(client)
    resp = client.post(
        "/support",
        data={"subject": "Run looks wrong", "body": "Dataset orders, run today."},
    )
    assert resp.status_code == 302
    page = client.get("/support?sent=1").get_data(as_text=True)
    assert "Message sent" in page
    assert "Run looks wrong" in page
    assert "no promised response time" in page
    # Non-admin cannot see the admin view.
    assert client.get("/admin/support").status_code == 404
    make_admin(db)
    admin = client.get("/admin/support").get_data(as_text=True)
    assert "Run looks wrong" in admin
    assert "tester" in admin
    with sqlite3.connect(db) as conn:
        mid = conn.execute("SELECT id FROM support_messages").fetchone()[0]
    resp = client.post(f"/admin/support/{mid}/handled")
    assert resp.status_code == 302
    with sqlite3.connect(db) as conn:
        handled = conn.execute(
            "SELECT handled_at FROM support_messages WHERE id=?", (mid,)
        ).fetchone()[0]
    assert handled is not None


def test_support_validation_and_rate_limit(app_client):
    client, _ = app_client
    register(client)
    resp = client.post("/support", data={"subject": "", "body": "x"})
    assert "subject" in resp.get_data(as_text=True)
    resp = client.post(
        "/support", data={"subject": "s", "body": "x" * 4001}
    )
    assert "4000" in resp.get_data(as_text=True)
    for i in range(pilot.MAX_SUPPORT_PER_HOUR):
        resp = client.post(
            "/support", data={"subject": f"s{i}", "body": "hello"}
        )
        assert resp.status_code == 302
    resp = client.post("/support", data={"subject": "one more", "body": "hi"})
    assert "wait before sending another" in resp.get_data(as_text=True)


def test_beta_terms_draft_marking(app_client):
    client, _ = app_client
    page = client.get("/beta-terms").get_data(as_text=True)
    assert "Draft" in page
    assert "pending owner and attorney" in page
    assert "free during the beta" in page
    assert "name may change" in page
    assert "Nothing converts to a paid plan" in page
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/beta-terms" in sitemap


def test_pilot_dashboard_truthful_zeros(app_client):
    client, db = app_client
    register(client)
    assert client.get("/admin/pilots").status_code == 404
    make_admin(db)
    page = client.get("/admin/pilots").get_data(as_text=True)
    assert "Active pilots (recorded, not churned): 0 of 10" in page
    assert "No pilots recorded yet" in page
    dash = pilot.pilot_dashboard(db)
    assert dash["active"] == 0
    assert dash["repeat_users"] == 0
    assert dash["stated_price"] == 0
    assert dash["fix_list_opens"] == 0


def test_pilot_dashboard_counts_records(app_client):
    client, db = app_client
    register(client)
    uid = store.get_user(db, "tester")["id"]
    with events.connect(db) as conn:
        events.pilot_upsert(
            conn, label="Pilot A", user_id=uid, stage="forwarded",
            stated_price_cents=2900, price_response="stated",
        )
        events.pilot_upsert(conn, label="Pilot B", stage="churned")
    dash = pilot.pilot_dashboard(db)
    assert dash["active"] == 1
    assert dash["forwarded"] == 1
    assert dash["stated_price"] == 1
    assert dash["paid"] == 0


def test_support_messages_deleted_with_account(app_client):
    client, db = app_client
    register(client)
    client.post("/support", data={"subject": "hi", "body": "hello"})
    uid = store.get_user(db, "tester")["id"]
    assert store.delete_account(db, uid)
    with sqlite3.connect(db) as conn:
        left = conn.execute("SELECT COUNT(*) FROM support_messages").fetchone()[0]
    assert left == 0


def test_support_secrets_redacted_before_storage(app_client):
    client, db = app_client
    register(client)
    client.post(
        "/support",
        data={
            "subject": "link broken",
            "body": "see https://x.example/share/abcdefghijklmnop1234 please",
        },
    )
    with sqlite3.connect(db) as conn:
        body = conn.execute("SELECT body FROM support_messages").fetchone()[0]
    assert "abcdefghijklmnop1234" not in body
    assert "[redacted]" in body


def test_support_status_codes_and_form_preservation(app_client):
    client, _ = app_client
    resp = client.get("/support")
    assert resp.status_code == 302
    assert "next=" in resp.location
    register(client)
    resp = client.post(
        "/support", data={"subject": "Keep me", "body": "x" * 4001}
    )
    assert resp.status_code == 400
    assert "Keep me" in resp.get_data(as_text=True)
    for i in range(pilot.MAX_SUPPORT_PER_HOUR):
        client.post("/support", data={"subject": f"s{i}", "body": "hi"})
    resp = client.post("/support", data={"subject": "more", "body": "hi"})
    assert resp.status_code == 429


def test_support_messages_in_export_and_deleted_with_account(app_client):
    client, db = app_client
    register(client)
    client.post(
        "/support",
        data={"subject": "Export me", "body": "Please include this."},
    )
    uid = store.get_user(db, "tester")["id"]
    data = store.export_account(db, uid)
    assert data["export_schema_version"] == 4
    assert data["support_messages_total"] == 1
    assert data["support_messages_included"] == 1
    assert data["support_messages_truncated"] is False
    assert data["support_messages"][0]["subject"] == "Export me"
    assert store.delete_account(db, uid) is True
    with sqlite3.connect(db) as conn:
        left = conn.execute(
            "SELECT COUNT(*) FROM support_messages"
        ).fetchone()[0]
    assert left == 0


def test_pilot_repeat_counts_only_pilot_accounts(app_client):
    client, db = app_client
    register(client)
    uid = store.get_user(db, "tester")["id"]
    with events.connect(db) as conn:
        events.pilot_upsert(conn, label="Pilot A", stage="activated")
    dash = pilot.pilot_dashboard(db)
    assert dash["pilot_repeat"] == 0
    assert dash["repeat_users"] == 0
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE pilot_records SET user_id=? WHERE label='Pilot A'",
            (uid,),
        )
        conn.execute(
            "INSERT INTO datasets (user_id, name, contract_json,"
            " created_at, measurement_repeat_3)"
            " VALUES (?, 'd', '{}', '2026-12-13', 1)",
            (uid,),
        )
        conn.commit()
    dash = pilot.pilot_dashboard(db)
    assert dash["pilot_repeat"] == 1
    assert dash["repeat_users"] == 1


def test_support_xss_escaped_and_redaction_covers_subject(app_client):
    client, db = app_client
    register(client)
    payload = "<script>alert(1)</script>"
    client.post(
        "/support",
        data={
            "subject": payload + " /share/abcdefghijklmnop1234?x=1#frag",
            "body": payload,
        },
    )
    page = client.get("/support").get_data(as_text=True)
    assert payload not in page
    assert "[redacted]" in page
    make_admin(db)
    admin = client.get("/admin/support").get_data(as_text=True)
    assert payload not in admin
    assert "&lt;script&gt;" in admin


def test_support_csrf_enforced(tmp_path):
    db = str(tmp_path / "csrf.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    client = app.test_client()
    client.post(
        "/register",
        data={"username": "csrfuser", "password": "password123"},
    )
    # Registration itself is CSRF-protected; log in via session seed
    # is not needed: a tokenless POST must be rejected either way.
    resp = client.post(
        "/support", data={"subject": "x", "body": "y"}
    )
    assert resp.status_code in (302, 400)
    if resp.status_code == 302:
        assert "/login" in resp.location


def test_fresh_database_schema_and_beta_terms_noindex(app_client):
    client, db = app_client
    client.get("/")  # first request runs schema init
    with sqlite3.connect(db) as conn:
        tables = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert "support_messages" in tables
    register(client)
    uid = store.get_user(db, "tester")["id"]
    data = store.export_account(db, uid)
    assert data["support_messages"] == []
    assert data["support_messages_total"] == 0
    resp = client.get("/beta-terms")
    assert resp.headers.get("X-Robots-Tag") == "noindex, nofollow"
    assert "version 1" in resp.get_data(as_text=True)
