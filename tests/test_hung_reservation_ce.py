"""Track CE: hung reservation saturation.

In-flight password-check reservations cap separately
from the failure caps, so hung checks make new checks
wait half a minute instead of locking anyone out for
fifteen. Unheartbeated reservations expire on a short
lease, reservations left by a previous process settle
free once at startup, and the ops page shows how many
checks are in flight without naming anyone.
"""

import hashlib
from datetime import datetime, timedelta, timezone

import events
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _ip_key(address):
    return hashlib.sha256(
        ("ops-ip:" + address).encode("utf-8")).hexdigest()


def _reserve(db, user_id, at, address):
    return store.record_ops_reauth_failure(
        db, user_id, now=at, ip_key=_ip_key(address),
        reserve=True)


def _expire_one(db, user_id, at, address):
    assert _reserve(db, user_id, at, address) is not None
    store.purge_ops_reauth_failures(
        db, now=at + timedelta(seconds=31))
    return at + timedelta(seconds=31)


def _make_app(tmp_path, monkeypatch):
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
    return app, client


def test_inflight_cap_separate_from_failure_caps(tmp_path):
    db = str(tmp_path / "test.db")
    # Fill every in-flight slot with hung checks from
    # other admins and addresses.
    for index in range(
            store.OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT):
        assert _reserve(
            db, 200 + index // 2, NOW,
            f"198.51.100.{index}") is not None
    # The next check cannot reserve, but nobody is
    # failure-locked: hung checks are not failures.
    assert _reserve(db, 999, NOW, "198.51.100.250") is None
    assert not store.ops_reauth_locked(db, 999, now=NOW)
    scope, _unlock = store.ops_reauth_spray_locked(
        db, _ip_key("198.51.100.250"), now=NOW)
    assert scope == ""
    failures, _unlock = store.ops_reauth_failures_in_window(
        db, 200, now=NOW)
    assert failures == 0
    # A confirmed failure still records while in-flight
    # slots are full: the caps are separate.
    assert store.record_ops_reauth_failure(
        db, 999, now=NOW,
        ip_key=_ip_key("198.51.100.250")) is not None
    # And the hung slots free themselves on the short
    # lease, no fifteen-minute wait.
    assert _reserve(
        db, 998, NOW + timedelta(seconds=31),
        "198.51.100.251") is not None


def test_inflight_admin_and_ip_caps(tmp_path):
    db = str(tmp_path / "test.db")
    # One admin holds at most two checks in flight.
    for _ in range(store.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT):
        assert _reserve(
            db, 11, NOW, "203.0.113.9") is not None
    assert _reserve(db, 11, NOW, "203.0.113.9") is None
    # One address holds at most five across admins.
    for user_id in (12, 13, 14):
        assert _reserve(
            db, user_id, NOW, "203.0.113.9") is not None
    assert _reserve(db, 15, NOW, "203.0.113.9") is None
    # Another address is unaffected.
    assert _reserve(db, 15, NOW, "198.51.100.4") is not None


def test_unheartbeated_lease_short_heartbeat_extends(
        tmp_path):
    db = str(tmp_path / "test.db")
    row_id = _reserve(db, 11, NOW, "203.0.113.9")
    assert row_id is not None
    count, age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=29))
    assert count == 1
    assert age == 29
    # No heartbeat: the slot frees at thirty seconds.
    count, age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=30))
    assert count == 0
    assert age is None
    # A heartbeated check keeps its slot past thirty.
    row_id = _reserve(
        db, 11, NOW + timedelta(seconds=31),
        "203.0.113.9")
    assert store.heartbeat_ops_reauth_reservation(
        db, row_id, now=NOW + timedelta(seconds=51))
    count, _age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=80))
    assert count == 1
    count, _age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=81))
    assert count == 0


def test_deploy_grace_settles_free_once(tmp_path):
    db = str(tmp_path / "test.db")
    at = NOW
    # Admin 11 already used the free expiry allowance.
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT):
        at = _expire_one(db, 11, at, "203.0.113.9")
    # Both admins have a check in flight when the
    # deploy lands.
    assert _reserve(db, 11, at, "203.0.113.9") is not None
    assert _reserve(db, 12, at, "198.51.100.4") is not None
    settled = store.settle_interrupted_reservations(
        db, now=at + timedelta(seconds=5))
    assert settled == 2
    # Once only: a second startup settles nothing more.
    assert store.settle_interrupted_reservations(
        db, now=at + timedelta(seconds=6)) == 0
    # Grace consumed no allowance and converted to no
    # failure for either admin.
    for user_id in (11, 12):
        failures, _unlock = \
            store.ops_reauth_failures_in_window(
                db, user_id, now=at + timedelta(seconds=6))
        assert failures == 0
    # Admin 12 still has the full free allowance.
    at = at + timedelta(seconds=6)
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT):
        at = _expire_one(db, 12, at, "198.51.100.4")
    failures, _unlock = store.ops_reauth_failures_in_window(
        db, 12, now=at)
    assert failures == 0
    # Admin 11, allowance already used, converts on the
    # next ordinary expiry: grace did not reset it.
    at = _expire_one(db, 11, at, "203.0.113.9")
    failures, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at)
    assert failures == 1


def test_confirm_after_grace_still_records_failure(
        tmp_path):
    db = str(tmp_path / "test.db")
    row_id = _reserve(db, 11, NOW, "203.0.113.9")
    store.settle_interrupted_reservations(
        db, now=NOW + timedelta(seconds=5))
    # The interrupted check somehow finishes and the
    # password was wrong: grace does not erase it.
    store.confirm_ops_reauth_failure(
        db, row_id, user_id=11,
        ip_key=_ip_key("203.0.113.9"),
        now=NOW + timedelta(seconds=6))
    failures, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW + timedelta(seconds=6))
    assert failures == 1
    # Settle is scoped to reservations created before
    # the new process started: one started after it
    # (rolling deploy, old instance still serving)
    # stays in flight.
    assert _reserve(
        db, 12, NOW + timedelta(seconds=10),
        "198.51.100.4") is not None
    assert store.settle_interrupted_reservations(
        db, now=NOW + timedelta(seconds=11),
        started_before=(NOW + timedelta(
            seconds=5)).timestamp()) == 0
    count, _age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=11))
    assert count == 1


def test_ops_page_shows_inflight_and_busy_refusal(
        tmp_path, monkeypatch):
    app, client = _make_app(tmp_path, monkeypatch)
    db = app.config["DB_PATH"]
    now = datetime.now(timezone.utc)
    assert _reserve(db, 41, now, "203.0.113.9") is not None
    assert _reserve(db, 42, now, "198.51.100.4") is not None
    body = client.get(
        "/admin/ops").get_data(as_text=True)
    assert "Password checks in flight across all " \
        "admins: 2" in body
    assert "oldest" in body
    # Fill the remaining in-flight slots with hung
    # checks, then even the correct password waits,
    # with busy wording, not a lockout.
    for index in range(
            store.OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT - 2):
        assert _reserve(
            db, 300 + index // 2, now,
            f"192.0.2.{index}") is not None
    response = client.post(
        "/admin/ops/snooze",
        data={"days": "1", "password": "password123"})
    assert response.status_code == 429
    body = response.get_data(as_text=True)
    assert "already in flight" in body
    assert "not a lockout" in body
    assert "does not count toward your " \
        "password-failure limit" in body
    assert "across all admin accounts" in body
    assert "Try again after" in body
    assert "only the password needs" in body
    assert 'value="1" checked' in body
    assert "password123" not in body
    assert response.headers["Retry-After"] == "30"
    # The form stays usable for the retry.
    assert "disabled" not in body
    # A restart settles the hung checks free, and the
    # ops page shows none in flight.
    app2 = create_app(db_path=db)
    app2.config["TESTING"] = True
    app2.config["WTF_CSRF_ENABLED"] = False
    client2 = app2.test_client()
    client2.post(
        "/login",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    body = client2.get(
        "/admin/ops").get_data(as_text=True)
    assert "Password checks in flight across all " \
        "admins: 0" in body
