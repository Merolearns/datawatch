"""Track UH pins: the email token lifecycle lives in
email_token_lifecycle.py and is re-exported by email_tokens,
webhook_email_tags, and store as the identical objects.

Behavior pins use fixed clocks and a minimal schema; no raw
token value is ever printed or asserted on, only row fields
and outcomes.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import email_token_lifecycle
import email_tokens
import store
import webhook_email_tags

NAMES = (
    "EMAIL_TOKEN_TTL_SECONDS",
    "EMAIL_TOKEN_MAX_PER_HOUR",
    "create_email_token",
    "peek_email_token",
    "consume_email_token",
    "invalidate_email_tokens",
)

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    db = str(tmp_path / "uh.db")
    with email_tokens._connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY, username TEXT,
                password_hash TEXT, created_at TEXT,
                session_version INTEGER, session_epoch INTEGER,
                measurement_source TEXT, is_admin INTEGER,
                timezone TEXT
            );
            CREATE TABLE dataset_settings (dataset_id INTEGER PRIMARY KEY);
            CREATE TABLE alerts (id INTEGER PRIMARY KEY);
            """
        )
        email_tokens._init_email(conn)
        conn.execute(
            "INSERT INTO users (id, username) VALUES (1, 'owner'), (2, 'other')"
        )
    return db


def test_leaf_binds_the_reexported_names():
    for name in NAMES:
        assert hasattr(email_token_lifecycle, name)


def test_identity_at_every_hop():
    for name in NAMES:
        leaf_obj = getattr(email_token_lifecycle, name)
        assert getattr(email_tokens, name) is leaf_obj
        assert getattr(webhook_email_tags, name) is leaf_obj
        assert getattr(store, name) is leaf_obj


def test_constants_values_and_identity():
    assert email_token_lifecycle.EMAIL_TOKEN_TTL_SECONDS == 30 * 60
    assert email_token_lifecycle.EMAIL_TOKEN_MAX_PER_HOUR == 5
    assert email_tokens.EMAIL_TOKEN_TTL_SECONDS is (
        email_token_lifecycle.EMAIL_TOKEN_TTL_SECONDS
    )


def test_module_home_is_the_leaf():
    for name in NAMES[2:]:
        assert getattr(email_token_lifecycle, name).__module__ == (
            "email_token_lifecycle"
        )


def test_token_key_helper_identity():
    assert email_tokens._token_key is email_token_lifecycle._token_key


def test_leaf_import_is_isolated():
    code = (
        "import sys; import email_token_lifecycle; "
        "assert 'email_tokens' not in sys.modules; "
        "assert 'webhook_email_tags' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pickle_by_leaf_path_round_trips():
    for name in NAMES[2:]:
        fn = getattr(email_token_lifecycle, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_pickle_by_old_path_resolves_through_reexport(tmp_path):
    target = str(tmp_path / "oldpath.pkl")
    code = (
        "import pickle, email_token_lifecycle as leaf; "
        "leaf.create_email_token.__module__ = 'email_tokens'; "
        "data = pickle.dumps(leaf.create_email_token, protocol=2); "
        f"open({target!r}, 'wb').write(data)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
    code2 = (
        "import pickle, email_tokens, email_token_lifecycle as leaf; "
        f"data = open({target!r}, 'rb').read(); "
        "assert pickle.loads(data) is leaf.create_email_token"
    )
    subprocess.run([sys.executable, "-c", code2], check=True)


def test_create_peek_consume_round_trip(tmp_path):
    db = _db(tmp_path)
    assert email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-a", now=NOW
    )
    row = email_tokens.peek_email_token(db, "raw-a", "verify", now=NOW)
    assert row["user_id"] == 1
    assert row["purpose"] == "verify"
    assert row["email"] == "a@example.com"
    assert row["expires_at"] == (
        NOW + timedelta(seconds=email_token_lifecycle.EMAIL_TOKEN_TTL_SECONDS)
    ).isoformat()
    used = email_tokens.consume_email_token(db, "raw-a", "verify", now=NOW)
    assert used["user_id"] == 1
    assert email_tokens.peek_email_token(db, "raw-a", "verify", now=NOW) is None
    assert email_tokens.consume_email_token(db, "raw-a", "verify", now=NOW) is None


def test_stored_row_holds_no_raw_token(tmp_path):
    db = _db(tmp_path)
    raw = "raw-secret-value"
    assert email_tokens.create_email_token(db, 1, "verify", "a@example.com", raw, now=NOW)
    with email_tokens._connect(db) as conn:
        stored = conn.execute("SELECT token_hash FROM email_tokens").fetchone()[0]
    assert stored != raw
    assert raw not in stored


def test_wrong_purpose_and_unknown_token_refused(tmp_path):
    db = _db(tmp_path)
    assert email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-b", now=NOW
    )
    assert email_tokens.peek_email_token(db, "raw-b", "reset", now=NOW) is None
    assert email_tokens.consume_email_token(db, "raw-b", "reset", now=NOW) is None
    assert email_tokens.peek_email_token(db, "nope", "verify", now=NOW) is None
    assert email_tokens.consume_email_token(db, "nope", "verify", now=NOW) is None


def test_expired_token_refused(tmp_path):
    db = _db(tmp_path)
    assert email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-c", now=NOW
    )
    later = NOW + timedelta(
        seconds=email_token_lifecycle.EMAIL_TOKEN_TTL_SECONDS + 1
    )
    assert email_tokens.peek_email_token(db, "raw-c", "verify", now=later) is None
    assert email_tokens.consume_email_token(db, "raw-c", "verify", now=later) is None


def test_newest_token_wins(tmp_path):
    db = _db(tmp_path)
    assert email_tokens.create_email_token(
        db, 1, "reset", "a@example.com", "raw-old", now=NOW
    )
    assert email_tokens.create_email_token(
        db, 1, "reset", "a@example.com", "raw-new", now=NOW
    )
    assert email_tokens.consume_email_token(db, "raw-old", "reset", now=NOW) is None
    assert email_tokens.consume_email_token(db, "raw-new", "reset", now=NOW)


def test_hourly_cap_refuses(tmp_path):
    db = _db(tmp_path)
    cap = email_token_lifecycle.EMAIL_TOKEN_MAX_PER_HOUR
    for i in range(cap):
        assert email_tokens.create_email_token(
            db, 1, "verify", "a@example.com", f"raw-{i}", now=NOW
        )
    assert not email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-over", now=NOW
    )
    assert email_tokens.create_email_token(
        db, 1, "reset", "a@example.com", "raw-other-purpose", now=NOW
    )
    assert email_tokens.create_email_token(
        db, 2, "verify", "b@example.com", "raw-other-user", now=NOW
    )


def test_invalidate_scopes(tmp_path):
    db = _db(tmp_path)
    assert email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-v", now=NOW
    )
    assert email_tokens.create_email_token(
        db, 1, "reset", "a@example.com", "raw-r", now=NOW
    )
    email_tokens.invalidate_email_tokens(db, 1, purpose="verify")
    assert email_tokens.peek_email_token(db, "raw-v", "verify", now=NOW) is None
    assert email_tokens.peek_email_token(db, "raw-r", "reset", now=NOW) is not None
    email_tokens.invalidate_email_tokens(db, 1)
    assert email_tokens.peek_email_token(db, "raw-r", "reset", now=NOW) is None


def test_round_trip_through_store_namespace(tmp_path):
    db = _db(tmp_path)
    assert store.create_email_token(db, 2, "verify", "b@example.com", "raw-s", now=NOW)
    row = store.peek_email_token(db, "raw-s", "verify", now=NOW)
    assert row["user_id"] == 2
    assert store.consume_email_token(db, "raw-s", "verify", now=NOW)["email"] == (
        "b@example.com"
    )


def test_patch_leaf_constant_governs_body(monkeypatch, tmp_path):
    db = _db(tmp_path)
    monkeypatch.setattr(email_token_lifecycle, "EMAIL_TOKEN_MAX_PER_HOUR", 0)
    assert not email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-p", now=NOW
    )


def test_patch_facade_constant_does_not_govern_body(monkeypatch, tmp_path):
    db = _db(tmp_path)
    monkeypatch.setattr(email_tokens, "EMAIL_TOKEN_MAX_PER_HOUR", 0)
    assert email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-q", now=NOW
    )


def test_patch_asymmetry_function_bindings(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(email_tokens, "create_email_token", sentinel)
    assert email_token_lifecycle.create_email_token is not sentinel
    assert store.create_email_token is not sentinel
    monkeypatch.undo()
    monkeypatch.setattr(email_token_lifecycle, "create_email_token", sentinel)
    assert email_tokens.create_email_token is not sentinel
    assert store.create_email_token is not sentinel


def test_patch_asymmetry_store_and_tags_namespaces(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(store, "create_email_token", sentinel)
    assert email_token_lifecycle.create_email_token is not sentinel
    assert email_tokens.create_email_token is not sentinel
    monkeypatch.undo()
    monkeypatch.setattr(webhook_email_tags, "peek_email_token", sentinel)
    assert email_token_lifecycle.peek_email_token is not sentinel
    assert email_tokens.peek_email_token is not sentinel
    assert store.peek_email_token is not sentinel


def test_token_key_seam_lives_in_the_leaf(monkeypatch, tmp_path):
    db = _db(tmp_path)
    fixed = lambda raw: "fixed-hash"  # noqa: E731
    monkeypatch.setattr(email_token_lifecycle, "_token_key", fixed)
    assert email_tokens.create_email_token(
        db, 1, "verify", "a@example.com", "raw-one", now=NOW
    )
    assert email_tokens.peek_email_token(db, "raw-two", "verify", now=NOW)
    monkeypatch.undo()
    second = tmp_path / "second"
    second.mkdir()
    db2 = _db(second)
    monkeypatch.setattr(email_tokens, "_token_key", fixed)
    assert email_tokens.create_email_token(
        db2, 1, "verify", "a@example.com", "raw-one", now=NOW
    )
    assert email_tokens.peek_email_token(db2, "raw-two", "verify", now=NOW) is None
    assert email_tokens.peek_email_token(db2, "raw-one", "verify", now=NOW)
