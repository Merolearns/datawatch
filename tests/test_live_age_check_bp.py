"""Track BP: live previous-secret age check.

Past fourteen days the previous secret stops verifying in
a running process, not only at restart. A missing rotation
date starts a first-sighting grace clock recorded in the
database. The override may carry an expiry date, past
which refusal and the live cutoff return.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest

import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _days_ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%d")


def _start(tmp_path, monkeypatch, **config):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    for name in ("DATAWATCH_SECRET",
                 "DATAWATCH_SECRET_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS",
                 "DATAWATCH_SECRET_PREVIOUS_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS_SINCE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    return create_app(db_path=str(tmp_path / "test.db"))


def test_live_cutoff_boundary(tmp_path):
    db = str(tmp_path / "test.db")
    allowed = store.previous_secret_verification_allowed
    # Day fourteen still verifies, day fifteen does not.
    assert allowed("old", _days_ago(14), now=NOW)
    assert not allowed("old", _days_ago(15), now=NOW)
    # Override holds it open; expired override does not.
    assert allowed("old", _days_ago(30), override=True,
                   now=NOW)
    assert allowed("old", _days_ago(30), override=True,
                   override_until=_days_ago(0), now=NOW)
    assert not allowed("old", _days_ago(30), override=True,
                       override_until=_days_ago(1), now=NOW)
    # No basis date yet: verifies until a sighting exists.
    assert allowed("old", "", now=NOW)
    assert not allowed("old", "", first_seen_text=_days_ago(15),
                       now=NOW)
    # The gate returns the secret or nothing, and logs the
    # cutoff once per day.
    assert store.previous_secret_for_verification(
        db, "old", _days_ago(14), now=NOW) == "old"
    assert store.previous_secret_for_verification(
        db, "old", _days_ago(15), now=NOW) == ""
    assert store.previous_secret_for_verification(
        db, "old", _days_ago(30), override=True,
        override_until=_days_ago(1), now=NOW) == ""


def test_live_cutoff_token_and_current_unaffected(tmp_path):
    # An old-key token verifies inside the window and stops
    # past it, while a current-key token always verifies.
    old_token = store.issue_create_token(
        "old-secret", 7, key_id="k2026")
    new_token = store.issue_create_token(
        "new-secret", 7, key_id="k2027")
    db = str(tmp_path / "test.db")
    for since, old_ok in ((_days_ago(14), True),
                          (_days_ago(15), False)):
        previous = store.previous_secret_for_verification(
            db, "old-secret", since, now=NOW)
        got = store.valid_create_token(
            "new-secret", 7, old_token,
            previous_secret=previous, key_id="k2027",
            previous_key_id="k2026")
        assert bool(got) is old_ok
        assert store.valid_create_token(
            "new-secret", 7, new_token,
            previous_secret=previous, key_id="k2027",
            previous_key_id="k2026")


def test_first_sighting_grace(tmp_path):
    db = str(tmp_path / "test.db")
    first = store.record_previous_secret_sighting(
        db, "old-secret", "k2026", now=NOW)
    assert first == "2026-12-14"
    # Later sightings keep the first date; a different
    # previous secret starts its own clock.
    later = NOW + timedelta(days=20)
    assert store.record_previous_secret_sighting(
        db, "old-secret", "k2026", now=later) == first
    assert store.record_previous_secret_sighting(
        db, "other-secret", "k2025", now=later) == \
        "2027-01-03"
    # Only a hash is stored, never the secret value.
    import sqlite3
    rows = sqlite3.connect(db).execute(
        "SELECT secret_hash, key_id, first_seen FROM "
        "previous_secret_sightings").fetchall()
    assert all("old-secret" not in str(row) for row in rows)
    # Missing date: grace, then overdue, then cutoff, all
    # from the first sighting.
    grace_end = NOW + timedelta(
        days=store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS)
    assert store.previous_secret_for_verification(
        db, "old-secret", "", now=grace_end) == "old-secret"
    past_cutoff = NOW + timedelta(days=15)
    assert store.previous_secret_for_verification(
        db, "old-secret", "", now=past_cutoff) == ""


def test_override_expiry_guard():
    guard = store.previous_secret_guard
    # Expired override: refusal returns and says so.
    error, _ = guard("old", _days_ago(30), override=True,
                     override_until=_days_ago(1), now=NOW)
    assert "past the 14-day limit" in error
    assert "override expired" in error
    # Unexpired override: warning only.
    error, warning = guard(
        "old", _days_ago(30), override=True,
        override_until=_days_ago(0), now=NOW)
    assert error == "" and "past the seven-day" in warning
    # Unparseable expiry refuses.
    error, _ = guard("old", _days_ago(3), override=True,
                     override_until="soon", now=NOW)
    assert "OVERRIDE_UNTIL is not a" in error


def test_override_expiry_startup(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError) as exc:
        _start(
            tmp_path, monkeypatch,
            DATAWATCH_SECRET="new-secret",
            DATAWATCH_SECRET_KEY_ID="k2027",
            DATAWATCH_SECRET_PREVIOUS="old-secret",
            DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
            DATAWATCH_SECRET_PREVIOUS_SINCE="2026-01-01",
            DATAWATCH_SECRET_PREVIOUS_OVERRIDE="1",
            DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL="2026-02-01")
    assert "override expired" in str(exc.value)


def test_ops_overdue_without_date(tmp_path, monkeypatch):
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="new-secret",
        DATAWATCH_SECRET_KEY_ID="k2027",
        DATAWATCH_SECRET_PREVIOUS="old-secret",
        DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026")
    db = app.config["DB_PATH"]
    store.init_db(db)
    # Backdate the sighting past the grace period.
    old = (datetime.now(timezone.utc)
           - timedelta(days=10)).date().isoformat()
    # Startup already recorded today's sighting; move it
    # back to simulate ten days passing.
    import sqlite3
    conn = sqlite3.connect(db)
    conn.execute(
        "UPDATE previous_secret_sightings "
        "SET first_seen = ?", (old,))
    conn.commit()
    conn.close()
    assert store.previous_secret_first_seen(
        db, "old-secret") == old
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post(
        "/register",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    import events
    events.main([
        "set-admin", "--db", db,
        "--username", "operator"])
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "OVERDUE" in body
    assert "first observed: " + old in body
    assert "old-secret" not in body
    assert "verifying now: yes" in body


def test_cutoff_logs_once_per_day(tmp_path, caplog):
    db = str(tmp_path / "test.db")
    with caplog.at_level(logging.WARNING, logger="store"):
        for _ in range(3):
            assert store.previous_secret_for_verification(
                db, "old", _days_ago(20), now=NOW) == ""
    lines = [r for r in caplog.records
             if "no longer verifies" in r.getMessage()]
    assert len(lines) == 1


def test_late_recorded_date_cannot_extend(tmp_path):
    db = str(tmp_path / "test.db")
    store.record_previous_secret_sighting(
        db, "old-secret", "k2026",
        now=NOW - timedelta(days=20))
    # Recording a recent rotation date afterwards does not
    # revive verification past sighting plus fourteen.
    assert store.previous_secret_for_verification(
        db, "old-secret", _days_ago(1), now=NOW) == ""
    assert not store.previous_secret_verification_allowed(
        "old-secret", _days_ago(1),
        first_seen_text=_days_ago(20), now=NOW)


def test_sighting_failure_fails_closed(tmp_path):
    # No rotation date and the sighting cannot be recorded:
    # the previous secret does not verify, rather than
    # verifying forever with no clock.
    bad_db = str(tmp_path / "missing-dir" / "test.db")
    assert store.previous_secret_for_verification(
        bad_db, "old-secret", "", now=NOW) == ""
    # With a recorded in-window date it still verifies.
    assert store.previous_secret_for_verification(
        bad_db, "old-secret", _days_ago(3),
        now=NOW) == "old-secret"
