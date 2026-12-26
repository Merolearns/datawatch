"""Track TO: snapshot history genesis in ack_schema_genesis."""

import hashlib
import json
import pickle
import sqlite3
import subprocess
import sys

import ack_schema
import ack_schema_genesis
import dbconn

LEAF = ack_schema_genesis._backfill_snapshot_genesis

SCHEMA_SHA = (
    "63ddb087cf735581543b62c323d33bc455cfee12c627214331efabf7"
    "e8703714"
)
WA_COLUMNS = [
    "id", "dataset_id", "contract_version_id", "column_name",
    "rule", "value", "note", "scope", "expires_at",
    "consumed_at", "consumed_run_id", "revoked_at",
    "created_by_user_id", "created_at", "observed_count",
    "ceiling", "expiry_alerted_at", "expired_alerted_at",
    "reactivated_alerted_at", "group_value",
    "last_matched_count", "last_matched_run_id",
    "rule_fingerprint", "observed_deviation", "deviation_bound",
    "deviation_bounds_by_group", "materiality_percent",
    "backfilled_at", "backfill_provisional_until",
    "backfill_confirmed_at", "backfill_declined_at",
    "review_deadline_at", "review_warned_at",
    "review_paused_alerted_at", "review_snoozed_at",
    "review_snooze_reason", "provisional_basis", "review_basis",
    "last_refill_at",
]


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _seeded_conn():
    conn = _conn()
    ack_schema._init_warning_acknowledgements(conn)
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, column_name, rule, scope, created_at,"
        " provisional_basis, review_basis)"
        " VALUES (1, 'amount', 'required', 'run',"
        " '2026-01-01T00:00:00Z', ?, ?)",
        (
            json.dumps(
                {
                    "basis": "fixed",
                    "window_days": 30,
                    "set_at": "2026-01-02T03:04:05Z",
                }
            ),
            json.dumps({"basis": "cadence", "window_days": 14}),
        ),
    )
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, column_name, rule, scope, created_at,"
        " provisional_basis)"
        " VALUES (1, 'name', 'required', 'run',"
        " '2026-01-01T00:00:00Z', 'not-json')"
    )
    conn.commit()
    return conn


def _history(conn):
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT acknowledgement_id, kind, event, basis_json,"
            " window_days, operative_date, created_at"
            " FROM ack_snapshot_history ORDER BY id"
        ).fetchall()
    ]


def test_reexport_identity():
    assert ack_schema._backfill_snapshot_genesis is LEAF


def test_module_home():
    assert LEAF.__module__ == "ack_schema_genesis"


def test_resident_init_identity_chain_unchanged():
    import acks
    import store
    import store_init

    resident = ack_schema._init_warning_acknowledgements
    assert acks._init_warning_acknowledgements is resident
    assert store._init_warning_acknowledgements is resident
    assert store_init._init_warning_acknowledgements is resident


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import ack_schema_genesis;"
        " assert 'ack_schema' in sys.modules;"
        " assert 'acks' not in sys.modules;"
        " assert 'store' not in sys.modules;"
        " print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(LEAF, protocol=2)
    assert pickle.loads(blob) is LEAF


def test_schema_dump_golden():
    conn = _conn()
    ack_schema._init_warning_acknowledgements(conn)
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master"
        " WHERE name NOT LIKE 'sqlite_%' ORDER BY name, type"
    ).fetchall()
    dump = "\n".join(
        f"{r['type']}|{r['name']}|{r['tbl_name']}|{r['sql']}"
        for r in rows
    )
    assert hashlib.sha256(dump.encode()).hexdigest() == SCHEMA_SHA
    cols = [
        r["name"]
        for r in conn.execute(
            "PRAGMA table_info(warning_acknowledgements)"
        ).fetchall()
    ]
    assert cols == WA_COLUMNS


def test_genesis_round_trip(monkeypatch):
    monkeypatch.setattr(
        ack_schema, "_utc_now", lambda: "2026-02-03T04:05:06Z"
    )
    conn = _seeded_conn()
    ack_schema._init_warning_acknowledgements(conn)
    rows = _history(conn)
    assert rows == [
        (
            1,
            "provisional",
            "provisional_recorded",
            json.dumps(
                {
                    "basis": "fixed",
                    "window_days": 30,
                    "set_at": "2026-01-02T03:04:05Z",
                }
            ),
            30,
            None,
            "2026-01-02T03:04:05Z",
        ),
        (
            1,
            "review",
            "review_deadline_set",
            json.dumps({"basis": "cadence", "window_days": 14}),
            14,
            None,
            "2026-02-03T04:05:06Z",
        ),
    ]
    ack_schema._init_warning_acknowledgements(conn)
    assert _history(conn) == rows


def test_genesis_collaborators_resolve_through_ack_schema(
    monkeypatch,
):
    calls = []
    monkeypatch.setattr(
        ack_schema,
        "_record_snapshot_history",
        lambda *args: calls.append(args),
    )
    conn = _seeded_conn()
    ack_schema._init_warning_acknowledgements(conn)
    assert len(calls) == 2
    assert calls[0][1:] == (
        1,
        "provisional",
        "provisional_recorded",
        {
            "basis": "fixed",
            "window_days": 30,
            "set_at": "2026-01-02T03:04:05Z",
        },
        None,
        "2026-01-02T03:04:05Z",
    )
    assert calls[1][3] == "review_deadline_set"


def test_genesis_parse_patch_governs(monkeypatch):
    monkeypatch.setattr(
        ack_schema, "_parse_cadence_basis", lambda raw: None
    )
    conn = _seeded_conn()
    ack_schema._init_warning_acknowledgements(conn)
    assert _history(conn) == []


def test_facade_patch_does_not_rebind_init_call(monkeypatch):
    def boom(conn):
        raise AssertionError("facade binding must not be called")

    monkeypatch.setattr(
        ack_schema, "_backfill_snapshot_genesis", boom
    )
    conn = _seeded_conn()
    ack_schema._init_warning_acknowledgements(conn)
    assert len(_history(conn)) == 2


def test_leaf_patch_does_not_rebind_facade(monkeypatch):
    monkeypatch.setattr(
        ack_schema_genesis,
        "_backfill_snapshot_genesis",
        lambda conn: None,
    )
    assert ack_schema._backfill_snapshot_genesis is LEAF


def test_dbconn_round_trip(tmp_path):
    path = str(tmp_path / "acks.db")
    conn = dbconn.connect(path)
    try:
        ack_schema._init_warning_acknowledgements(conn)
        conn.commit()
        names = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master"
                " WHERE type = 'table'"
            ).fetchall()
        }
        assert {
            "warning_acknowledgements",
            "ack_matched_history",
            "ack_snapshot_history",
            "ack_refill_slots",
        } <= names
    finally:
        conn.close()
