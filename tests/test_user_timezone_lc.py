"""Track LC pins: owner timezone helpers live in user_timezone."""

import subprocess
import sys

import pytest

import store
import user_timezone
import webhook_email_tags

NAMES = (
    "_init_user_timezone",
    "valid_timezone_name",
    "set_user_timezone",
    "format_timestamp_in_timezone",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(user_timezone, name)
        assert getattr(webhook_email_tags, name) is leaf
        assert getattr(store, name) is leaf


def test_leaf_imports_without_resident():
    code = (
        "import sys; import user_timezone; "
        "assert 'webhook_email_tags' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_timezone_round_trip(tmp_path):
    db = str(tmp_path / "lc.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")

    assert user_timezone.valid_timezone_name("America/Los_Angeles")
    assert not user_timezone.valid_timezone_name("Not/AZone")
    assert not user_timezone.valid_timezone_name("")
    assert not user_timezone.valid_timezone_name("x" * 65)

    assert user_timezone.set_user_timezone(
        db, user_id, "America/Los_Angeles") == "America/Los_Angeles"
    # 12:00 UTC is 04:00 in Los Angeles in December (UTC-8).
    assert user_timezone.format_timestamp_in_timezone(
        "2026-12-01T12:00:00+00:00",
        "America/Los_Angeles") == "2026-12-01 04:00"
    # Naive input is read as UTC.
    assert user_timezone.format_timestamp_in_timezone(
        "2026-12-01T12:00:00", "UTC") == "2026-12-01 12:00"
    # Unset or unknown zones fall back to None.
    assert user_timezone.format_timestamp_in_timezone(
        "2026-12-01T12:00:00+00:00", None) is None
    assert user_timezone.format_timestamp_in_timezone(
        "2026-12-01T12:00:00+00:00", "Not/AZone") is None
    assert user_timezone.format_timestamp_in_timezone(
        "", "UTC") is None
    assert user_timezone.format_timestamp_in_timezone(
        "not-a-date", "UTC") is None

    with pytest.raises(ValueError):
        user_timezone.set_user_timezone(db, user_id, "Not/AZone")
    # Clearing returns None and stores NULL.
    assert user_timezone.set_user_timezone(db, user_id, "  ") is None
    assert store.set_user_timezone is user_timezone.set_user_timezone


def test_init_adds_timezone_column(tmp_path):
    import dbconn

    db = str(tmp_path / "lc-init.db")
    with dbconn.connect(db) as conn:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        user_timezone._init_user_timezone(conn)
        columns = [
            row["name"]
            for row in conn.execute("PRAGMA table_info(users)")
        ]
        assert "timezone" in columns
        # Idempotent: a second call is a no-op.
        user_timezone._init_user_timezone(conn)
