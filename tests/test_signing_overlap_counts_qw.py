"""Track QW pins: signing_overlap_counts leaf split.

The overlap counts read moved from
signing_purge_status into the signing_overlap_counts
leaf; signing_purge_status re-exports it by identity
so the chain leaf, signing_purge_status,
signing_purge, signing, store holds. Written fresh
for this track.
"""

import os
import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import dbconn
import signing
import signing_overlap_counts
import signing_purge
import signing_purge_status
import store

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def _seed(db_path, rows):
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE webhook_signing_secrets ("
            " id INTEGER PRIMARY KEY,"
            " dataset_id INTEGER,"
            " secret_enc TEXT,"
            " previous_secret_enc TEXT,"
            " overlap_until TEXT)")
        conn.executemany(
            "INSERT INTO webhook_signing_secrets"
            " (previous_secret_enc, overlap_until)"
            " VALUES (?, ?)", rows)


def test_reexport_identity_chain():
    leaf = signing_overlap_counts.signing_overlap_counts
    assert signing_purge_status.signing_overlap_counts is leaf
    assert signing_purge.signing_overlap_counts is leaf
    assert signing.signing_overlap_counts is leaf
    assert store.signing_overlap_counts is leaf


def test_module_home_is_leaf():
    fn = signing_overlap_counts.signing_overlap_counts
    assert fn.__module__ == "signing_overlap_counts"


def test_leaf_connect_is_dbconn_factory():
    assert signing_overlap_counts._connect is dbconn.connect


def test_leaf_imports_standalone():
    code = (
        "import sys\n"
        "import signing_overlap_counts\n"
        "assert 'signing_purge_status' not in sys.modules\n"
        "assert 'signing_purge' not in sys.modules\n"
        "print('ok')\n")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    fn = signing_overlap_counts.signing_overlap_counts
    assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    payload = (b"csigning_purge_status\n"
               b"signing_overlap_counts\n.")
    fn = pickle.loads(payload)
    assert fn is signing_overlap_counts.signing_overlap_counts


def test_counts_round_trip(tmp_path):
    db = str(tmp_path / "counts.db")
    future = (NOW + timedelta(hours=2)).isoformat()
    past = (NOW - timedelta(hours=2)).isoformat()
    _seed(db, [
        ("enc-a", future),
        ("enc-b", past),
        ("enc-c", past),
        (None, future),
        ("enc-d", None),
    ])
    result = signing_overlap_counts.signing_overlap_counts(
        db, now=NOW)
    assert result == {"active": 1, "expired_pending": 2}


def test_counts_missing_table_returns_none(tmp_path):
    db = str(tmp_path / "empty.db")
    with dbconn.connect(db) as conn:
        conn.execute("CREATE TABLE other (id INTEGER)")
    assert signing_overlap_counts.signing_overlap_counts(
        db, now=NOW) is None


def test_counts_missing_column_returns_none(tmp_path):
    db = str(tmp_path / "legacy.db")
    with dbconn.connect(db) as conn:
        conn.execute(
            "CREATE TABLE webhook_signing_secrets ("
            " id INTEGER PRIMARY KEY, secret_enc TEXT)")
    assert signing_overlap_counts.signing_overlap_counts(
        db, now=NOW) is None


def test_counts_empty_table_is_zero(tmp_path):
    db = str(tmp_path / "zero.db")
    _seed(db, [])
    assert signing_overlap_counts.signing_overlap_counts(
        db, now=NOW) == {"active": 0, "expired_pending": 0}
