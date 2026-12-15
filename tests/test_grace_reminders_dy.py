from datetime import datetime, timezone

import pytest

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


def _grandfathered(client, db, username="oldtimer"):
    client.post(
        "/register",
        data={"username": username,
              "password": "password123",
              "_test_no_beta_accept": "1"},
        follow_redirects=True)
    client.post("/logout")
    uid = store.get_user(db, username)["id"]
    # Backdate creation before the gate cutoff and clear any
    # fixture acceptance so the account is grandfathered.
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET created_at = '2026-12-01'"
            " WHERE id = ?", (uid,))
        conn.execute(
            "DELETE FROM beta_acceptances WHERE user_id = ?",
            (uid,))
        conn.execute(
            "DELETE FROM beta_acceptance_required"
            " WHERE user_id = ?", (uid,))
        conn.commit()
    return uid


def _state(db, uid, day):
    return pilot.beta_acceptance_state(
        db, uid, "oldtimer", created_at="2026-12-01",
        now=datetime(2027, 1, day, tzinfo=timezone.utc)
        if day <= 31 else datetime(
            2026, 12, day - 31, tzinfo=timezone.utc))


def test_escalation_thresholds(app_client):
    client, db = app_client
    uid = _grandfathered(client, db)
    # Deadline 2027-01-15.
    cases = [
        (datetime(2026, 12, 20, tzinfo=timezone.utc),
         "notice", 26),
        (datetime(2027, 1, 1, tzinfo=timezone.utc), "14", 14),
        (datetime(2027, 1, 5, tzinfo=timezone.utc), "14", 10),
        (datetime(2027, 1, 8, tzinfo=timezone.utc), "7", 7),
        (datetime(2027, 1, 13, tzinfo=timezone.utc), "7", 2),
        (datetime(2027, 1, 14, tzinfo=timezone.utc), "1", 1),
        (datetime(2027, 1, 15, tzinfo=timezone.utc),
         "past", 0),
    ]
    for now, level, days in cases:
        state = pilot.beta_acceptance_state(
            db, uid, "oldtimer",
            created_at="2026-12-01", now=now)
        assert state["grandfathered"], now
        assert state["reminder_level"] == level, now
        assert state["days_until_deadline"] == days, now
        assert state["past_deadline"] == (level == "past")


def test_dismiss_session_only(app_client):
    client, db = app_client
    _grandfathered(client, db)
    resp = client.post(
        "/login",
        data={"username": "oldtimer",
              "password": "password123"},
        follow_redirects=True)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Remind me next sign-in" in body
    resp = client.post("/beta-reminder-dismiss",
                       follow_redirects=True)
    assert "Remind me next sign-in" not in \
        resp.get_data(as_text=True)
    # Still dismissed later in the same session.
    resp = client.get("/")
    assert "Remind me next sign-in" not in \
        resp.get_data(as_text=True)
    # New session: reminder returns, never permanent.
    client.post("/logout")
    resp = client.post(
        "/login",
        data={"username": "oldtimer",
              "password": "password123"},
        follow_redirects=True)
    assert "Remind me next sign-in" in \
        resp.get_data(as_text=True)


def test_past_deadline_wording_pins():
    root = __file__.rsplit("/tests/", 1)[0]
    dash = open(root + "/templates/dashboard.html").read()
    accept = open(root + "/templates/beta_accept.html").read()
    assert "acceptance deadline has passed" in dash
    assert "acceptance deadline for existing accounts" \
        in accept
    assert "has passed" in accept
    for phrase in ("Two weeks left", "One week left",
                   "acceptance\n  becomes required"):
        assert phrase in dash


def test_dismiss_never_hides_blocked(app_client):
    client, db = app_client
    uid = _grandfathered(client, db)
    # Required account: dismiss is a no-op, gate stands.
    pilot.mark_beta_acceptance_required(db, uid, "oldtimer")
    client.post(
        "/login",
        data={"username": "oldtimer",
              "password": "password123"},
        follow_redirects=True)
    client.post("/beta-reminder-dismiss")
    with client.session_transaction() as sess:
        assert "beta_reminder_dismissed_level" not in sess
    resp = client.get("/")
    assert "accept the beta terms" in \
        resp.get_data(as_text=True)
