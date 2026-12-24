"""Track PG: 30-day acknowledgement renewal extracted to ack_renewal.

Pins: identity across the re-export chain, leaf isolation,
pickle paths (leaf path plus hand-built old-path references
resolving through the re-exports), helper identity, and the
renew round trip with its refusal paths.
"""

import os
import pickle
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import ack_ceiling
import ack_core
import ack_matcher
import ack_renewal
import acks
import audit
import store
import store_init

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def _seeded_db(tmp_path, scope="days_30"):
    db_path = str(tmp_path / "pg.db")
    store_init.init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO users (id, username, password_hash, created_at)"
        " VALUES (1, 'owner', 'x', '2026-12-20T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO datasets (id, user_id, name, contract_json,"
        " created_at, current_contract_version_id) VALUES"
        " (1, 1, 'ds', '{}', '2026-12-20T00:00:00+00:00', 1)"
    )
    cur = conn.execute(
        "INSERT INTO warning_acknowledgements (dataset_id,"
        " contract_version_id, column_name, rule, scope, expires_at,"
        " created_by_user_id, created_at, expiry_alerted_at,"
        " expired_alerted_at) VALUES (1, 1, 'amount', 'range', ?,"
        " '2026-12-25T00:00:00+00:00', 1,"
        " '2026-12-20T00:00:00+00:00', '2026-12-24T00:00:00+00:00',"
        " '2026-12-24T00:00:00+00:00')",
        (scope,),
    )
    ack_id = cur.lastrowid
    conn.commit()
    conn.close()
    return db_path, ack_id


def test_identity_across_chain():
    leaf = ack_renewal.renew_acknowledgement
    assert ack_ceiling.renew_acknowledgement is leaf
    assert acks.renew_acknowledgement is leaf
    assert store.renew_acknowledgement is leaf
    assert leaf.__module__ == "ack_renewal"


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import ack_renewal\n"
        "bad = [m for m in ('ack_ceiling', 'acks', 'store')"
        " if m in sys.modules]\n"
        "sys.exit(1 if bad else 0)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.dirname(os.path.abspath(__file__)) + "/..",
        capture_output=True,
    )
    assert result.returncode == 0


def test_helper_identity():
    assert ack_renewal._connect is ack_core._connect
    assert ack_renewal._owned_dataset is ack_core._owned_dataset
    assert ack_renewal._ack_is_active is ack_matcher._ack_is_active
    assert ack_renewal._audit is audit._audit


def test_globals_identity():
    import timeutil
    from datetime import timedelta

    assert ack_renewal.timeutil is timeutil
    assert ack_renewal.timedelta is timedelta


def test_pickle_leaf_path():
    fn = ack_renewal.renew_acknowledgement
    assert pickle.loads(pickle.dumps(fn)) is fn


def test_pickle_old_paths_resolve_through_reexports():
    for module in ("ack_ceiling", "acks", "store"):
        payload = f"c{module}\nrenew_acknowledgement\n.".encode()
        assert pickle.loads(payload) is ack_renewal.renew_acknowledgement


def test_renew_round_trip(tmp_path):
    db_path, ack_id = _seeded_db(tmp_path)
    ok, error = ack_ceiling.renew_acknowledgement(
        db_path, ack_id, 1, 1, now=NOW
    )
    assert (ok, error) == (True, None)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT expires_at, expiry_alerted_at, expired_alerted_at"
        " FROM warning_acknowledgements WHERE id = ?",
        (ack_id,),
    ).fetchone()
    conn.close()
    assert row["expires_at"] == "2027-01-23T00:00:00+00:00"
    assert row["expiry_alerted_at"] is None
    assert row["expired_alerted_at"] is None


def test_renew_refuses_other_scopes(tmp_path):
    db_path, ack_id = _seeded_db(tmp_path, scope="next_delivery")
    ok, error = ack_renewal.renew_acknowledgement(
        db_path, ack_id, 1, 1, now=NOW
    )
    assert ok is False
    assert error == (
        "Only 30-day acknowledgements can be renewed. "
        "Revoke and acknowledge again to change the scope."
    )


def test_renew_refuses_non_owner(tmp_path):
    db_path, ack_id = _seeded_db(tmp_path)
    ok, error = ack_renewal.renew_acknowledgement(
        db_path, ack_id, 1, 999, now=NOW
    )
    assert (ok, error) == (False, "Dataset not found.")


def test_renew_refuses_missing_acknowledgement(tmp_path):
    db_path, _ack_id = _seeded_db(tmp_path)
    ok, error = ack_renewal.renew_acknowledgement(
        db_path, 9999, 1, 1, now=NOW
    )
    assert (ok, error) == (
        False,
        "That acknowledgement is no longer active.",
    )


def test_renew_refuses_expired_acknowledgement(tmp_path):
    db_path, ack_id = _seeded_db(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE warning_acknowledgements SET expires_at = ?"
        " WHERE id = ?",
        ("2026-12-23T00:00:00+00:00", ack_id),
    )
    conn.commit()
    conn.close()
    ok, error = ack_renewal.renew_acknowledgement(
        db_path, ack_id, 1, 1, now=NOW
    )
    assert (ok, error) == (
        False,
        "That acknowledgement is no longer active.",
    )


def test_renew_writes_audit_entry(tmp_path):
    db_path, ack_id = _seeded_db(tmp_path)
    ok, _error = ack_renewal.renew_acknowledgement(
        db_path, ack_id, 1, 1, now=NOW
    )
    assert ok is True
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT event_type FROM audit_log"
        " WHERE event_type = 'warning_acknowledgement_renewed'"
    ).fetchall()
    conn.close()
    assert len(rows) == 1
