"""Track HP: re-auth audit writers extracted to reauth_audit."""

import sqlite3
import subprocess
import sys
from pathlib import Path

import reauth
import reauth_audit
import store

NAMES = [
    "audit_ops_reauth_failure",
    "audit_ops_reauth_spray_lock",
    "audit_ops_reauth_inflight_refusal",
]


def _events(db):
    conn = sqlite3.connect(db)
    try:
        return [row[0] for row in conn.execute(
            "SELECT event_type FROM audit_log ORDER BY id")]
    finally:
        conn.close()


def test_identity_across_modules():
    assert len(NAMES) == 3
    for name in NAMES:
        assert getattr(reauth, name) is getattr(
            reauth_audit, name), name
        assert getattr(store, name) is getattr(
            reauth_audit, name), name


def test_leaf_imports_without_reauth():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import reauth_audit; "
        "assert 'reauth' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_failure_and_spray_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "hp-admin", "x")
    reauth_audit.audit_ops_reauth_failure(db, uid, "snooze")
    reauth_audit.audit_ops_reauth_spray_lock(
        db, uid, "snooze", "ip")
    # Same scope inside the window dedupes to one audit.
    reauth_audit.audit_ops_reauth_spray_lock(
        db, uid, "snooze", "ip")
    assert _events(db) == [
        "previous_secret_ops_reauth_failed",
        "previous_secret_ops_reauth_spray_locked",
    ]


def test_inflight_refusal_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "hp-admin-2", "x")
    reauth_audit.audit_ops_reauth_inflight_refusal(
        db, uid, "snooze")
    # A second refusal inside the window adds no row.
    reauth_audit.audit_ops_reauth_inflight_refusal(
        db, uid, "snooze")
    assert _events(db) == [
        "previous_secret_ops_reauth_inflight_refused"]
