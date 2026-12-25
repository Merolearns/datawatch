"""Track RT pins: alert email claims live in email_alert_claims.

The claim pair and the target lookup moved out of email_tokens;
email_tokens re-exports them so webhook_email_tags and store keep
the identical objects. These pins hold the identity chain, the
module home, leaf isolation, both pickle directions, and real
database round trips for the claim and lookup behavior.
"""

import pickle
import sqlite3
import subprocess
import sys
from pathlib import Path

import dbconn
import email_alert_claims
import email_tokens
import store
import timeutil
import webhook_email_tags

NAMES = ("claim_alert_email", "release_alert_email", "get_alert_email_target")
ROOT = Path(__file__).resolve().parent.parent


def _seed_db(tmp_path):
    db_path = str(tmp_path / "claims.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE alerts (id INTEGER PRIMARY KEY, email_claimed_at TEXT);
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, email TEXT, email_verified_at TEXT
        );
        CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE dataset_settings (
            dataset_id INTEGER PRIMARY KEY, email_alerts INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO alerts (id) VALUES (1), (2);
        INSERT INTO users (id, email, email_verified_at)
            VALUES (1, 'owner@example.com', '2026-01-01T00:00:00Z'),
                   (2, 'unverified@example.com', NULL);
        INSERT INTO datasets (id, user_id) VALUES (10, 1), (11, 2), (12, 1);
        INSERT INTO dataset_settings (dataset_id, email_alerts)
            VALUES (10, 1), (11, 1), (12, 0);
        """
    )
    conn.commit()
    conn.close()
    return db_path


def test_reexport_identity_chain():
    for name in NAMES:
        leaf = getattr(email_alert_claims, name)
        assert getattr(email_tokens, name) is leaf
        assert getattr(webhook_email_tags, name) is leaf
        assert getattr(store, name) is leaf


def test_module_home():
    for name in NAMES:
        assert getattr(email_alert_claims, name).__module__ == "email_alert_claims"


def test_collaborator_identity():
    assert email_alert_claims._connect is dbconn.connect
    assert email_alert_claims._utc_now is timeutil.utc_now_iso
    assert email_alert_claims._connect is email_tokens._connect
    assert email_alert_claims._utc_now is email_tokens._utc_now


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import email_alert_claims; "
        "assert 'email_tokens' not in sys.modules; "
        "assert 'store' not in sys.modules; print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    for name in NAMES:
        fn = getattr(email_alert_claims, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in NAMES:
        blob = b"\x80\x02cemail_tokens\n" + name.encode() + b"\n."
        assert pickle.loads(blob) is getattr(email_alert_claims, name)


def test_claim_round_trip(tmp_path):
    db_path = _seed_db(tmp_path)
    assert email_alert_claims.claim_alert_email(db_path, 1) is True
    assert email_alert_claims.claim_alert_email(db_path, 1) is False
    assert email_alert_claims.claim_alert_email(db_path, 999) is False
    assert email_alert_claims.claim_alert_email(db_path, None) is False
    assert email_alert_claims.claim_alert_email(db_path, 0) is False
    assert email_alert_claims.claim_alert_email(db_path, 2) is True


def test_release_round_trip(tmp_path):
    db_path = _seed_db(tmp_path)
    assert email_alert_claims.claim_alert_email(db_path, 1) is True
    email_alert_claims.release_alert_email(db_path, 1)
    assert email_alert_claims.claim_alert_email(db_path, 1) is True
    email_alert_claims.release_alert_email(db_path, None)
    email_alert_claims.release_alert_email(db_path, 0)


def test_target_round_trip(tmp_path):
    db_path = _seed_db(tmp_path)
    assert email_alert_claims.get_alert_email_target(db_path, 10) == "owner@example.com"
    assert email_alert_claims.get_alert_email_target(db_path, 11) is None
    assert email_alert_claims.get_alert_email_target(db_path, 12) is None
    assert email_alert_claims.get_alert_email_target(db_path, 999) is None


def test_patch_asymmetry_email_tokens_namespace(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(email_tokens, "claim_alert_email", sentinel)
    assert email_tokens.claim_alert_email is sentinel
    assert email_alert_claims.claim_alert_email is not sentinel
    assert store.claim_alert_email is not sentinel


def test_patch_asymmetry_leaf_namespace(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(email_alert_claims, "get_alert_email_target", sentinel)
    assert email_alert_claims.get_alert_email_target is sentinel
    assert email_tokens.get_alert_email_target is not sentinel
    assert store.get_alert_email_target is not sentinel
