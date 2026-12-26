"""Track TJ pins: latest_warning_groups lives in ack_latest_groups.

The function moved verbatim out of ack_queues; ack_queues
re-exports it and the identity chain through ack_review,
ack_lifecycle, acks, and store must hold. Round trips run on a
minimal-schema database seeded relative to fixed past stamps
only for expiry (a year-2000 expiry is expired at any run date).
"""

import json
import pickle
import sqlite3
import subprocess
import sys

import ack_core
import ack_latest_groups
import ack_lifecycle
import ack_matcher
import ack_queues
import ack_review
import acks
import store


def _seed(db_path):
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE datasets (
            id INTEGER PRIMARY KEY,
            current_contract_version_id INTEGER
        );
        CREATE TABLE runs (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER,
            created_at TEXT,
            violation_metadata_json TEXT
        );
        CREATE TABLE violations (
            id INTEGER PRIMARY KEY,
            run_id INTEGER,
            column_name TEXT,
            rule TEXT,
            value TEXT,
            acknowledged INTEGER,
            group_value TEXT,
            group_by TEXT,
            rule_fingerprint TEXT,
            severity TEXT
        );
        CREATE TABLE warning_acknowledgements (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER,
            column_name TEXT,
            rule TEXT,
            value TEXT,
            group_value TEXT,
            contract_version_id INTEGER,
            revoked_at TEXT,
            consumed_at TEXT,
            expires_at TEXT
        );
        """
    )
    conn.execute("INSERT INTO datasets VALUES (1, 10)")
    conn.execute(
        "INSERT INTO runs VALUES (2, 1, '2026-01-02T00:00:00', ?)",
        (json.dumps({"violations_truncated": True}),))
    v = ("INSERT INTO violations (run_id, column_name, rule, value,"
         " acknowledged, group_value, group_by, rule_fingerprint,"
         " severity) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
    conn.execute(v, (2, "email", "required", None, 0, None, None,
                     "f1", "warning"))
    conn.execute(v, (2, "email", "required", None, 0, None, None,
                     "f1", "warning"))
    conn.execute(v, (2, "age", "range", "abc", 0, "g1", "region",
                     "f2", "warning"))
    conn.execute(v, (2, "email", "format", "bad@", 1, None, None,
                     "f3", "warning"))
    conn.execute(v, (2, "age", "range", "abc", 0, "g1", "region",
                     "f2", "error"))
    a = ("INSERT INTO warning_acknowledgements (dataset_id,"
         " column_name, rule, value, group_value,"
         " contract_version_id, revoked_at, consumed_at, expires_at)"
         " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)")
    # Active ack covering email/required (value None matches any).
    conn.execute(a, (1, "email", "required", None, None, 10,
                     None, None, None))
    # Value mismatch: does not cover age/range.
    conn.execute(a, (1, "age", "range", "other", "g1", 10,
                     None, None, None))
    # Revoked: not active.
    conn.execute(a, (1, "age", "range", "abc", "g1", 10,
                     "2026-01-01T00:00:00", None, None))
    # Expired: not active.
    conn.execute(a, (1, "age", "range", "abc", "g1", 10,
                     None, None, "2000-01-01T00:00:00"))
    # Wrong contract version: not active.
    conn.execute(a, (1, "age", "range", "abc", "g1", 99,
                     None, None, None))
    conn.commit()
    conn.close()
    return db_path


def test_reexport_identity_every_hop():
    f = ack_latest_groups.latest_warning_groups
    assert ack_queues.latest_warning_groups is f
    assert ack_review.latest_warning_groups is f
    assert ack_lifecycle.latest_warning_groups is f
    assert acks.latest_warning_groups is f
    assert store.latest_warning_groups is f


def test_module_home():
    assert ack_latest_groups.latest_warning_groups.__module__ == (
        "ack_latest_groups")


def test_collaborator_identity():
    assert ack_latest_groups._connect is ack_core._connect
    assert ack_latest_groups._connect is ack_queues._connect
    assert ack_latest_groups._ack_status is ack_matcher._ack_status


def test_leaf_isolation_subprocess():
    code = (
        "import ack_latest_groups, sys; "
        "bad = [m for m in ('ack_queues', 'ack_review', 'store') "
        "if m in sys.modules]; "
        "print(bad)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        ack_latest_groups.latest_warning_groups, protocol=2)
    assert pickle.loads(blob) is ack_latest_groups.latest_warning_groups


def test_pickle_old_path_resolves_through_reexport():
    f = ack_latest_groups.latest_warning_groups
    original = f.__module__
    try:
        f.__module__ = "ack_queues"
        blob = pickle.dumps(f, protocol=2)
    finally:
        f.__module__ = original
    assert pickle.loads(blob) is f


def test_round_trip_groups(tmp_path):
    db = _seed(str(tmp_path / "probe.db"))
    run_id, groups, truncated = (
        ack_latest_groups.latest_warning_groups(db, 1))
    assert run_id == 2
    assert truncated is True
    by_key = {(g["column"], g["rule"]): g for g in groups}
    assert set(by_key) == {
        ("email", "required"), ("age", "range"), ("email", "format")}
    assert by_key[("email", "required")]["count"] == 2
    # Covered by the active acknowledgement.
    assert by_key[("email", "required")]["acknowledged"] is True
    # Mismatched, revoked, expired, and wrong-version acks do not
    # cover the group.
    assert by_key[("age", "range")]["acknowledged"] is False
    assert by_key[("age", "range")]["count"] == 1
    # Snapshot-acknowledged group stays acknowledged.
    assert by_key[("email", "format")]["acknowledged"] is True
    assert all(g["run_id"] == 2 for g in groups)


def test_round_trip_no_run(tmp_path):
    db = _seed(str(tmp_path / "probe.db"))
    assert ack_latest_groups.latest_warning_groups(db, 99) == (
        None, [], False)


def test_round_trip_limit(tmp_path):
    db = _seed(str(tmp_path / "probe.db"))
    run_id, groups, truncated = (
        ack_latest_groups.latest_warning_groups(db, 1, limit=1))
    assert run_id == 2
    assert len(groups) == 1


def test_facade_patch_does_not_rebind_leaf():
    sentinel = object()
    original = ack_queues.latest_warning_groups
    try:
        ack_queues.latest_warning_groups = sentinel
        assert ack_latest_groups.latest_warning_groups is original
    finally:
        ack_queues.latest_warning_groups = original


def test_leaf_patch_does_not_rebind_facade():
    sentinel = object()
    original = ack_latest_groups.latest_warning_groups
    try:
        ack_latest_groups.latest_warning_groups = sentinel
        assert ack_queues.latest_warning_groups is original
    finally:
        ack_latest_groups.latest_warning_groups = original
