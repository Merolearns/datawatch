"""Track BY: global re-auth spray limit.

Step-up password failures also cap per client address
and across all admins, so spraying many admin accounts
locks the ops password check even when no single admin
reached the per-admin limit. Signing in is unaffected.
Failure rows go with a deleted account.
"""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import events
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _ip_key(address):
    return hashlib.sha256(
        ("ops-ip:" + address).encode("utf-8")).hexdigest()


def _count(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures"
        ).fetchone()[0]


def test_ip_cap_across_admins(tmp_path):
    db = str(tmp_path / "test.db")
    sprayer = _ip_key("203.0.113.9")
    # Three admins, five failures each, one address:
    # no admin is past the per-admin limit on their own
    # next try from elsewhere, but the address is done.
    for user_id in (11, 12, 13):
        for _ in range(store.OPS_REAUTH_LIMIT):
            store.record_ops_reauth_failure(
                db, user_id, now=NOW, ip_key=sprayer)
    scope, unlock = store.ops_reauth_spray_locked(
        db, sprayer, now=NOW)
    assert scope == "ip"
    assert unlock == "00:15 UTC"
    # A different address is not spray-locked, and the
    # global cap is not reached yet.
    scope, _unlock = store.ops_reauth_spray_locked(
        db, _ip_key("198.51.100.4"), now=NOW)
    assert scope == ""
    # Further failures from the capped address are not
    # recorded, so the wait never extends.
    store.record_ops_reauth_failure(
        db, 14, now=NOW + timedelta(minutes=10),
        ip_key=sprayer)
    assert _count(db) == store.OPS_REAUTH_IP_LIMIT
    later = NOW + timedelta(minutes=16)
    scope, _unlock = store.ops_reauth_spray_locked(
        db, sprayer, now=later)
    assert scope == ""


def test_global_cap_across_addresses(tmp_path):
    db = str(tmp_path / "test.db")
    # Thirty failures spread over admins and addresses,
    # none hitting a narrower cap.
    for index in range(store.OPS_REAUTH_GLOBAL_LIMIT):
        store.record_ops_reauth_failure(
            db, 100 + index % 10, now=NOW,
            ip_key=_ip_key(f"203.0.113.{index}"))
    assert _count(db) == store.OPS_REAUTH_GLOBAL_LIMIT
    scope, _unlock = store.ops_reauth_spray_locked(
        db, _ip_key("198.51.100.99"), now=NOW)
    assert scope == "global"
    # The thirty-first failure is not recorded.
    store.record_ops_reauth_failure(
        db, 999, now=NOW, ip_key=_ip_key("198.51.100.99"))
    assert _count(db) == store.OPS_REAUTH_GLOBAL_LIMIT


def test_spray_refusal_wording_audit_and_login(
        tmp_path, monkeypatch):
    for name in ("DATAWATCH_SECRET",
                 "DATAWATCH_SECRET_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS",
                 "DATAWATCH_SECRET_PREVIOUS_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS_SINCE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL",
                 "DATAWATCH_OPS_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "DATAWATCH_SECRET", "current-secret-value")
    monkeypatch.setenv(
        "DATAWATCH_SECRET_PREVIOUS",
        "previous-secret-value")
    monkeypatch.setenv(
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID", "k2026")
    since = (datetime.now(timezone.utc)
             - timedelta(days=10)).strftime("%Y-%m-%d")
    monkeypatch.setenv(
        "DATAWATCH_SECRET_PREVIOUS_SINCE", since)
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post(
        "/register",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    events.main([
        "set-admin", "--db", app.config["DB_PATH"],
        "--username", "operator"])
    # Spray from the test client's address against
    # other admins until the address cap bites.
    db = app.config["DB_PATH"]
    now = datetime.now(timezone.utc)
    for user_id in (21, 22, 23):
        for _ in range(store.OPS_REAUTH_LIMIT):
            store.record_ops_reauth_failure(
                db, user_id, now=now,
                ip_key=_ip_key("127.0.0.1"))
    # Even the correct password is refused, plainly,
    # with entries kept.
    response = client.post(
        "/admin/ops/snooze",
        data={"days": "3", "password": "password123"})
    assert response.status_code == 429
    body = response.get_data(as_text=True)
    assert "from this network address" in body
    assert "signing in" in body
    assert "not affected" in body
    assert 'value="3" checked' in body
    assert "password123" not in body
    assert response.headers["Retry-After"] == "900"
    # The refusal is audited with scope only.
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT event_type, metadata_json "
            "FROM audit_log WHERE event_type = "
            "'previous_secret_ops_reauth_spray_locked'"
        ).fetchall()
    assert len(rows) == 1
    assert '"scope": "ip"' in rows[0][1]
    assert "127.0.0.1" not in rows[0][1]
    # Signing in still works during the spray lock.
    client.post("/logout", follow_redirects=True)
    response = client.post(
        "/login",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    assert response.status_code == 200
    assert b"Log out" in response.data


def test_deleted_admin_rows_purged(tmp_path):
    db = str(tmp_path / "test.db")
    store.init_db(db)
    user_id = store.create_user(db, "gone-admin", "x")
    store.record_ops_reauth_failure(
        db, user_id, now=NOW, ip_key=_ip_key("203.0.113.9"))
    assert _count(db) == 1
    assert store.delete_account(db, user_id)
    assert _count(db) == 0


def test_reservation_counts_before_verification(tmp_path):
    db = str(tmp_path / "test.db")
    # Reserved attempts fill the separate in-flight cap
    # while verification would still be running (track
    # CE), so a parallel burst cannot guess past it,
    # but they never count toward the failure caps.
    reserved = []
    for index in range(
            store.OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT):
        row_id = store.record_ops_reauth_failure(
            db, 200 + index // 2, now=NOW,
            ip_key=_ip_key(f"198.51.100.{index}"),
            reserve=True)
        assert row_id is not None
        reserved.append(row_id)
    assert store.record_ops_reauth_failure(
        db, 999, now=NOW,
        ip_key=_ip_key("198.51.100.250"),
        reserve=True) is None
    scope, _unlock = store.ops_reauth_spray_locked(
        db, _ip_key("198.51.100.250"), now=NOW)
    assert scope == ""
    # Releasing one reservation (a successful check)
    # frees exactly one in-flight slot.
    store.release_ops_reauth_attempt(db, reserved[0])
    assert store.record_ops_reauth_failure(
        db, 999, now=NOW,
        ip_key=_ip_key("198.51.100.250"),
        reserve=True) is not None
