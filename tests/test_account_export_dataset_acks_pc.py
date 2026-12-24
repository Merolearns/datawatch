"""Track PC pins: the account export acknowledgement lists
(acknowledgements, snapshot history, refill slots) moved from
account_export_dataset into the account_export_dataset_acks leaf.

Pins: identity (the helpers are one object across the leaf and
the re-exporting parent), module homes, leaf isolation, helper
round trips including ranged totals, call-time cap reads,
byte-identical export output against the pre-split golden
hashes, the beta acceptance section shape, and the preserved
export_dataset_id quirk (the last included dataset id, or the
caller parameter when no dataset is included).
"""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import account_export
import account_export_dataset
import account_export_dataset_acks
import account_export_sections
import export_caps
import store

REPO_ROOT = Path(__file__).resolve().parent.parent

HELPERS = (
    "_export_acknowledgements",
    "_export_acknowledgement_history",
    "_export_acknowledgement_refill_slots",
)

# Golden hashes of the seeded export, recorded from the
# pre-split code (main 5790009) with the seed below; the split
# must reproduce them byte for byte. The beta acceptance section
# is excluded from the hashed bytes: the test harness records
# an acceptance for the seeded user with a wall-clock stamp, so
# that section is environment-supplied; it is shape-pinned
# separately below. Every other byte is compared exactly.
GOLDEN_FULL_SHA256 = (
    "2424cbaaf2dba504320f441173f7b14de64b8fc6fe0ef51250dfa316b5f9ca37"
)
GOLDEN_FULL_LEN = 9156
GOLDEN_MISSING_SHA256 = (
    "a4b63916aecfc236f28ee13c15ae7ef01a72e31c305b98175131aab41df4322a"
)
GOLDEN_MISSING_LEN = 3160


def _seed(db_path):
    """One user, one dataset, one run, and fixed acknowledgement,
    history, slot, and webhook rows; wall-clock stamps normalized
    so the export bytes are reproducible."""
    store.init_db(db_path)
    uid = store.create_user(db_path, "exporter", "fakehash")
    contract = {
        "name": "Orders",
        "columns": [
            {"name": "order_id", "type": "string", "required": True,
             "unique": True, "min": None, "max": None,
             "pattern": None, "allowed": None},
            {"name": "amount", "type": "number", "required": True,
             "unique": False, "min": 0, "max": None,
             "pattern": None, "allowed": None},
            {"name": "status", "type": "string", "required": True,
             "unique": False, "min": None, "max": None,
             "pattern": None, "allowed": ["paid", "pending"]},
        ],
    }
    ds_id = store.create_dataset(db_path, uid, "Orders", contract)
    ds = store.get_dataset(db_path, ds_id)
    version_id = ds["current_contract_version_id"]
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO runs"
        " (dataset_id, filename, score, errors, warnings,"
        " total_rows, checks_run, column_stats_json, created_at,"
        " contract_version_id, source, violation_metadata_json)"
        " VALUES (?, 'orders.csv', 75.0, 2, 1, 4, 12, '{}',"
        " '2026-01-03T00:00:00Z', ?, 'manual',"
        " '{\"violations_total\": 3,"
        " \"violations_truncated\": false}')",
        (ds_id, version_id),
    )
    run_id = conn.execute(
        "SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO violations"
        " (run_id, row_no, column_name, rule, severity, message,"
        " value)"
        " VALUES (?, 2, 'amount', 'min', 'error', 'below min', '-3')",
        (run_id,),
    )
    conn.execute(
        "INSERT INTO violations"
        " (run_id, row_no, column_name, rule, severity, message,"
        " value)"
        " VALUES (?, 3, 'status', 'allowed', 'error',"
        " 'not allowed', 'shipped')",
        (run_id,),
    )
    conn.execute(
        "INSERT INTO schedules"
        " (dataset_id, interval_minutes, enabled, last_run_at,"
        " next_run_at)"
        " VALUES (?, 1440, 1, '2026-01-03T00:00:00Z',"
        " '2026-01-04T00:00:00Z')",
        (ds_id,),
    )
    conn.execute(
        "INSERT INTO alert_rules"
        " (dataset_id, score_below, errors_above, warnings_above)"
        " VALUES (?, 90.0, 0, 3)",
        (ds_id,),
    )
    conn.execute(
        "INSERT INTO dataset_settings"
        " (dataset_id, source_url, source_header_name,"
        " source_header_host, webhook_url, freshness_time,"
        " freshness_utc_offset_minutes, row_count_change_pct,"
        " email_alerts, expected_interval_days, updated_at)"
        " VALUES (?, 'https://example.com/orders.csv', NULL, NULL,"
        " NULL, '09:00', 0, 25.0, 0, 1, '2026-01-02T00:00:00Z')",
        (ds_id,),
    )
    conn.execute(
        "INSERT INTO dataset_tags (dataset_id, tag, created_at)"
        " VALUES (?, 'client-a', '2026-01-02T00:00:00Z')",
        (ds_id,),
    )
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, contract_version_id, column_name, rule,"
        " value, note, scope, expires_at, created_by_user_id,"
        " created_at, observed_count, ceiling, group_value)"
        " VALUES (?, ?, 'amount', 'min', '-3', 'known refund',"
        " 'value', '2026-06-01T00:00:00Z', ?,"
        " '2026-01-05T00:00:00Z', 2, 5, NULL)",
        (ds_id, version_id, uid),
    )
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, contract_version_id, column_name, rule,"
        " value, note, scope, expires_at, created_by_user_id,"
        " created_at)"
        " VALUES (?, ?, 'status', 'allowed', 'shipped', NULL,"
        " 'value', NULL, ?, '2026-01-06T00:00:00Z')",
        (ds_id, version_id, uid),
    )
    ack_ids = [r[0] for r in conn.execute(
        "SELECT id FROM warning_acknowledgements ORDER BY id")]
    conn.execute(
        "INSERT INTO ack_snapshot_history"
        " (acknowledgement_id, kind, event, basis_json,"
        " window_days, operative_date, created_at)"
        " VALUES (?, 'review', 'review_deadline_set',"
        " '{\"set_at\": \"2026-01-05T00:00:00Z\"}', 30,"
        " '2026-02-04', '2026-01-05T00:00:00Z')",
        (ack_ids[0],),
    )
    conn.execute(
        "INSERT INTO ack_snapshot_history"
        " (acknowledgement_id, kind, event, basis_json,"
        " window_days, operative_date, created_at)"
        " VALUES (?, 'provisional', 'provisional_recorded',"
        " '{\"set_at\": \"2026-01-06T00:00:00Z\"}', NULL,"
        " NULL, '2026-01-06T00:00:00Z')",
        (ack_ids[1],),
    )
    conn.execute(
        "INSERT INTO ack_refill_slots"
        " (dataset_id, column_name, rule, queue_time, updated_at)"
        " VALUES (?, 'amount', 'min', '2026-01-05T01:00:00Z',"
        " '2026-01-05T01:00:00Z')",
        (ds_id,),
    )
    conn.execute(
        "INSERT INTO ack_refill_slots"
        " (dataset_id, column_name, rule, queue_time, updated_at)"
        " VALUES (?, 'status', 'allowed', '2026-01-06T01:00:00Z',"
        " '2026-01-06T01:00:00Z')",
        (ds_id,),
    )
    conn.execute(
        "INSERT INTO webhook_deliveries"
        " (dataset_id, alert_id, is_test, is_probe, outcome,"
        " http_status, error_type, attempts, created_at)"
        " VALUES (?, NULL, 0, 0, 'delivered', 200, NULL, 1,"
        " '2026-01-07T00:00:00Z')",
        (ds_id,),
    )
    for table in ("users", "workspaces", "datasets",
                  "contract_versions", "runs", "audit_log"):
        conn.execute(
            f"UPDATE {table}"
            " SET created_at = '2026-01-01T00:00:00Z'")
    conn.execute(
        "UPDATE measurement_events"
        " SET occurred_at = '2026-01-01T00:00:00Z'")
    conn.commit()
    conn.close()
    return uid, ds_id


def _export_data(db_path, uid, **kwargs):
    data = store.export_account(db_path, uid, **kwargs)
    data["exported_at"] = "FIXED"
    return data


def _export_bytes(db_path, uid, **kwargs):
    data = _export_data(db_path, uid, **kwargs)
    # Excluded from the hashed bytes: the beta acceptance
    # section is recorded by the test harness with a wall-clock
    # stamp. It is shape-pinned in
    # test_beta_acceptance_section_shape.
    data.pop("beta_acceptances")
    data.pop("beta_acceptances_status")
    return json.dumps(data, sort_keys=True).encode()


def _ranged(since=None, until=None):
    def ranged(column):
        clause, params = "", []
        if since:
            clause += f" AND {column} >= ?"
            params.append(since)
        if until:
            clause += f" AND {column} <= ?"
            params.append(until)
        return clause, params

    return ranged


def test_helpers_identity_across_modules():
    for name in HELPERS:
        assert getattr(account_export_dataset, name) is getattr(
            account_export_dataset_acks, name)
    assert (account_export_sections._export_dataset
            is account_export_dataset._export_dataset)
    assert (account_export._export_dataset
            is account_export_dataset._export_dataset)


def test_module_homes():
    assert (account_export_dataset._export_dataset.__module__
            == "account_export_dataset")
    for name in HELPERS:
        assert getattr(
            account_export_dataset_acks, name).__module__ == (
                "account_export_dataset_acks")


def test_leaf_isolation():
    code = (
        "import sys; "
        "import account_export_dataset_acks; "
        "bad = [m for m in ('account_export_dataset',"
        " 'account_export_sections', 'account_export', 'store')"
        " if m in sys.modules]; "
        "assert not bad, bad"
    )
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_ack_helpers_round_trip(tmp_path):
    db_path = str(tmp_path / "export.db")
    _uid, ds_id = _seed(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    offset_of = lambda name: 0  # noqa: E731
    acks, acks_total = (
        account_export_dataset_acks._export_acknowledgements(
            conn, ds_id, _ranged(), offset_of))
    assert acks_total == 2
    assert [a["column_name"] for a in acks] == ["status", "amount"]
    assert acks[1]["note"] == "known refund"
    assert acks[1]["observed_count"] == 2
    history, history_total = (
        account_export_dataset_acks
        ._export_acknowledgement_history(
            conn, ds_id, _ranged(), offset_of))
    assert history_total == 2
    assert [h["kind"] for h in history] == [
        "provisional", "review"]
    assert history[1]["operative_date"] == "2026-02-04"
    slots, slots_total = (
        account_export_dataset_acks
        ._export_acknowledgement_refill_slots(
            conn, ds_id, _ranged(), offset_of))
    assert slots_total == 2
    assert [s["column_name"] for s in slots] == ["amount", "status"]
    conn.close()


def test_ack_helpers_ranged_filter(tmp_path):
    db_path = str(tmp_path / "export.db")
    _uid, ds_id = _seed(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    offset_of = lambda name: 0  # noqa: E731
    ranged = _ranged(since="2026-01-05T12:00:00Z")
    acks, acks_total = (
        account_export_dataset_acks._export_acknowledgements(
            conn, ds_id, ranged, offset_of))
    assert acks_total == 1
    assert acks[0]["column_name"] == "status"
    _history, history_total = (
        account_export_dataset_acks
        ._export_acknowledgement_history(
            conn, ds_id, ranged, offset_of))
    assert history_total == 1
    slots, slots_total = (
        account_export_dataset_acks
        ._export_acknowledgement_refill_slots(
            conn, ds_id, _ranged(since="2026-01-06T00:00:00Z"),
            offset_of))
    assert slots_total == 1
    assert slots[0]["column_name"] == "status"
    conn.close()


def test_full_export_golden_bytes(tmp_path):
    db_path = str(tmp_path / "export.db")
    uid, _ds_id = _seed(db_path)
    blob = _export_bytes(db_path, uid)
    assert len(blob) == GOLDEN_FULL_LEN
    assert hashlib.sha256(blob).hexdigest() == GOLDEN_FULL_SHA256


def test_missing_dataset_export_golden_bytes(tmp_path):
    db_path = str(tmp_path / "export.db")
    uid, _ds_id = _seed(db_path)
    blob = _export_bytes(db_path, uid, dataset_id=999999)
    assert len(blob) == GOLDEN_MISSING_LEN
    assert (hashlib.sha256(blob).hexdigest()
            == GOLDEN_MISSING_SHA256)


def test_beta_acceptance_section_shape(tmp_path):
    db_path = str(tmp_path / "export.db")
    uid, _ds_id = _seed(db_path)
    data = _export_data(db_path, uid)
    entries = data["beta_acceptances"]
    if entries:
        assert data["beta_acceptances_status"] == "recorded"
        for entry in entries:
            assert set(entry) == {
                "accepted_at", "method", "terms_hash", "version"}
    else:
        assert data["beta_acceptances_status"] == "unavailable"


def test_caps_read_at_call_time(tmp_path, monkeypatch):
    # The leaf reads caps through the export_caps module at call
    # time, so patching the module attribute governs the leaf
    # exactly as it governed the parent before the split.
    db_path = str(tmp_path / "export.db")
    _uid, ds_id = _seed(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    offset_of = lambda name: 0  # noqa: E731
    monkeypatch.setattr(
        export_caps, "EXPORT_MAX_ACKS_PER_DATASET", 1)
    acks, acks_total = (
        account_export_dataset_acks._export_acknowledgements(
            conn, ds_id, _ranged(), offset_of))
    assert acks_total == 2
    assert len(acks) == 1
    monkeypatch.setattr(
        export_caps, "EXPORT_MAX_REFILL_SLOTS_PER_DATASET", 1)
    slots, slots_total = (
        account_export_dataset_acks
        ._export_acknowledgement_refill_slots(
            conn, ds_id, _ranged(), offset_of))
    assert slots_total == 2
    assert len(slots) == 1
    conn.close()


def test_export_dataset_id_quirk(tmp_path):
    # Preserved quirk, pinned not fixed: export_dataset_id is the
    # last included dataset id when any dataset is included, and
    # the caller parameter when none is.
    db_path = str(tmp_path / "export.db")
    uid, first_id = _seed(db_path)
    contract = {
        "name": "Second",
        "columns": [
            {"name": "order_id", "type": "string",
             "required": True, "unique": True, "min": None,
             "max": None, "pattern": None, "allowed": None},
        ],
    }
    second_id = store.create_dataset(
        db_path, uid, "Second", contract)
    assert second_id != first_id
    full = store.export_account(db_path, uid)
    assert full["export_dataset_id"] == second_id
    scoped = store.export_account(db_path, uid, dataset_id=first_id)
    assert scoped["export_dataset_id"] == first_id
    missing = store.export_account(
        db_path, uid, dataset_id=999999)
    assert missing["export_dataset_id"] == 999999
    assert missing["datasets"] == []
