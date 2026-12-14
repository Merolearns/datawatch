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


def send_message(client, subject="Help", body="Something broke."):
    resp = client.post(
        "/support", data={"subject": subject, "body": body}
    )
    assert resp.status_code == 302


def message_id(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id FROM support_messages ORDER BY id DESC"
        ).fetchone()[0]


def test_thread_lifecycle(app_client):
    client, db = app_client
    register(client)
    send_message(client)
    mid = message_id(db)
    events.main(["set-admin", "--db", db, "--username", "tester"])
    resp = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "Looking into it now."},
    )
    assert resp.status_code == 302
    page = client.get("/support").get_data(as_text=True)
    assert "Looking into it now." in page
    assert "Beta operator" in page
    assert "open" in page
    client.post(f"/admin/support/{mid}/handled")
    page = client.get("/support").get_data(as_text=True)
    assert "handled" in page
    # A user follow-up reopens the thread.
    resp = client.post(
        f"/support/{mid}/follow-up",
        data={"body": "Still broken today."},
    )
    assert resp.status_code == 302
    page = client.get("/support").get_data(as_text=True)
    assert "Still broken today." in page
    with sqlite3.connect(db) as conn:
        handled = conn.execute(
            "SELECT handled_at FROM support_messages WHERE id=?",
            (mid,),
        ).fetchone()[0]
    assert handled is None
    admin = client.get("/admin/support").get_data(as_text=True)
    assert "Still broken today." in admin
    assert "Looking into it now." in admin


def test_follow_up_ownership_and_login(app_client):
    client, db = app_client
    register(client)
    send_message(client)
    mid = message_id(db)
    client.post("/logout")
    resp = client.post(
        f"/support/{mid}/follow-up", data={"body": "hi"}
    )
    assert resp.status_code == 302
    assert "/login" in resp.location
    register(client, "other")
    resp = client.post(
        f"/support/{mid}/follow-up", data={"body": "not mine"}
    )
    assert resp.status_code == 404
    # Non-admin cannot reply as operator.
    resp = client.post(
        f"/admin/support/{mid}/reply", data={"body": "fake"}
    )
    assert resp.status_code == 404
    with sqlite3.connect(db) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM support_replies"
        ).fetchone()[0]
    assert count == 0


def test_redaction_on_replies(app_client):
    client, db = app_client
    register(client)
    send_message(client)
    mid = message_id(db)
    secret = "sk-" + "a" * 24
    client.post(
        f"/support/{mid}/follow-up",
        data={"body": f"my key is {secret} sorry"},
    )
    events.main(["set-admin", "--db", db, "--username", "tester"])
    client.post(
        f"/admin/support/{mid}/reply",
        data={"body": f"never share {secret}"},
    )
    with sqlite3.connect(db) as conn:
        bodies = [r[0] for r in conn.execute(
            "SELECT body FROM support_replies ORDER BY id"
        )]
    assert len(bodies) == 2
    assert all(secret not in b for b in bodies)
    assert all("[redacted]" in b for b in bodies)


def test_follow_up_rate_limit_shares_budget(app_client):
    client, db = app_client
    register(client)
    send_message(client)
    mid = message_id(db)
    for i in range(pilot.MAX_SUPPORT_PER_HOUR - 1):
        client.post(
            f"/support/{mid}/follow-up", data={"body": f"note {i}"}
        )
    client.post(
        f"/support/{mid}/follow-up", data={"body": "one too many"}
    )
    with sqlite3.connect(db) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM support_replies"
        ).fetchone()[0]
    assert count == pilot.MAX_SUPPORT_PER_HOUR - 1


def test_admin_pagination(app_client):
    client, db = app_client
    register(client)
    events.main(["set-admin", "--db", db, "--username", "tester"])
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        for i in range(pilot.ADMIN_PAGE_SIZE + 3):
            conn.execute(
                "INSERT INTO support_messages"
                " (user_id, subject, body, created_at)"
                " VALUES (?, ?, 'b', '2026-12-13T00:00:00+00:00')",
                (uid, f"subject-{i:02d}"),
            )
        conn.commit()
    page1 = client.get("/admin/support").get_data(as_text=True)
    assert "Next page" in page1
    assert "subject-00" not in page1
    import re
    href = re.search(
        r'href="(/admin/support\?cursor=[^"]+)"', page1
    ).group(1).replace("&amp;", "&")
    page2 = client.get(href).get_data(as_text=True)
    assert "subject-00" in page2
    assert "Next page" not in page2
    assert "First page" in page2
    # A malformed cursor lands on the first page, not an error.
    clamped = client.get(
        "/admin/support?cursor=bogus"
    ).get_data(as_text=True)
    assert "subject-00" not in clamped


def test_pilot_pagination(app_client):
    client, db = app_client
    register(client)
    events.main(["set-admin", "--db", db, "--username", "tester"])
    for i in range(pilot.ADMIN_PAGE_SIZE + 2):
        events.main([
            "pilot-upsert", "--db", db, "--label", f"pilot-{i:02d}",
            "--stage", "recruited",
        ])
    page1 = client.get("/admin/pilots").get_data(as_text=True)
    assert "Page 1 of 2" in page1
    assert "pilot-00" in page1
    page2 = client.get(
        "/admin/pilots?page=2"
    ).get_data(as_text=True)
    assert "Page 2 of 2" in page2
    # Aggregates cover every pilot, not just the page.
    assert f"Active pilots (recorded, not churned): " \
        f"{pilot.ADMIN_PAGE_SIZE + 2}" in page2


def test_account_help_public(app_client):
    client, _ = app_client
    resp = client.get("/account-help")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "Forgot your password" in page
    assert "no promised response time" in " ".join(page.split())
    assert "support messages need a" in page.lower()
    login = client.get("/login").get_data(as_text=True)
    assert "/account-help" in login
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/account-help" in sitemap


def test_export_and_delete_cover_replies(app_client):
    client, db = app_client
    register(client)
    send_message(client)
    mid = message_id(db)
    client.post(
        f"/support/{mid}/follow-up", data={"body": "more detail"}
    )
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
    export = store.export_account(db, uid)
    assert export["export_schema_version"] == 5
    assert export["support_replies_total"] == 1
    assert export["support_replies"][0]["body"] == "more detail"
    assert export["support_replies"][0]["author"] == "user"
    assert store.delete_account(db, uid)
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM support_messages"
        ).fetchone()[0] == 0
