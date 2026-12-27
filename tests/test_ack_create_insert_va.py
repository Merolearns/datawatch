"""Track VA pins: the acknowledgement row insert and
audit entry phase of create_warning_acknowledgement
lives in ack_create_insert as _insert_acknowledgement,
bound by ack_create_perform and called at the exact
original position. The leaf resolves the stored-text
converters and the audit writer (_decimal_text,
_deviation_bounds_by_group_text, _audit) through the
ack_create_perform module object at call time, so
patching any of them on ack_create_perform governs the
phase exactly as it governed the inline block; patching
the phase name on ack_create_perform governs the
resident call, while rebinding the name on the leaf
does not rebind the resident.
"""

import dis
import json
import os
import pickle
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import ack_core
import ack_create
import ack_create_insert
import ack_create_perform
import acks
import engine
import store

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
CONTRACT = {"columns": [
    {"name": "email", "type": "string", "pattern": r".+@.+",
     "severity": "warning"},
]}
ROWS = [{"email": "bad"}, {"email": "also-bad"},
        {"email": "good@example.com"}]


@pytest.fixture()
def seeded(tmp_path):
    db_path = str(tmp_path / "datawatch.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "owner", "hash")
    dataset_id = store.create_dataset(
        db_path, user_id, "Clients", CONTRACT)
    result = engine.validate(ROWS, CONTRACT)
    run_id = store.save_run(
        db_path, dataset_id, "clients.csv", result)
    return db_path, user_id, dataset_id, run_id


def _stored_ack(db_path, ack_id):
    with ack_core._connect(db_path) as conn:
        return conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ?", (ack_id,),
        ).fetchone()


def _ack_count(db_path):
    with ack_core._connect(db_path) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM warning_acknowledgements"
        ).fetchone()[0]


def _run_fresh(code):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=str(ROOT),
        env=env, check=True,
    )


def test_leaf_binding_identity():
    assert (
        ack_create_perform._insert_acknowledgement
        is ack_create_insert._insert_acknowledgement
    )


def test_module_homes():
    assert (
        ack_create_insert._insert_acknowledgement.__module__
        == "ack_create_insert"
    )
    assert (
        ack_create_perform
        .create_warning_acknowledgement.__module__
        == "ack_create_perform"
    )


def test_creation_identity_chain():
    fn = ack_create_perform.create_warning_acknowledgement
    assert ack_create.create_warning_acknowledgement is fn
    assert acks.create_warning_acknowledgement is fn
    assert store.create_warning_acknowledgement is fn


def test_leaf_isolation_subprocess():
    _run_fresh(
        "import sys\n"
        "import ack_create_insert\n"
        "assert 'ack_create_perform' in sys.modules\n"
        "assert 'ack_create' not in sys.modules\n"
        "assert 'acks' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )


def test_import_orders_subprocess():
    for first, second in (
        ("ack_create_insert", "ack_create_perform"),
        ("ack_create_perform", "ack_create_insert"),
    ):
        _run_fresh(
            f"import {first}, {second}\n"
            "import ack_create_insert, ack_create_perform\n"
            "assert (ack_create_perform"
            "._insert_acknowledgement\n"
            "        is ack_create_insert"
            "._insert_acknowledgement)\n"
        )


def test_pickle_by_leaf_path_in_process():
    fn = ack_create_insert._insert_acknowledgement
    blob = pickle.dumps(fn, protocol=2)
    assert pickle.loads(blob) is fn


def test_pickle_by_leaf_path_subprocess():
    _run_fresh(
        "import pickle\n"
        "import ack_create_insert\n"
        "fn = ack_create_insert._insert_acknowledgement\n"
        "blob = pickle.dumps(fn, protocol=2)\n"
        "assert pickle.loads(blob) is fn\n"
    )


def test_leaf_direct_round_trip(seeded):
    db_path, user_id, dataset_id, _run_id = seeded
    with ack_core._connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = ack_core._owned_dataset(conn, dataset_id, user_id)
        workspace_id = row["workspace_id"]
        ack_id = ack_create_insert._insert_acknowledgement(
            conn, dataset_id, user_id, row, "region",
            "sum_equals", None, "noted", "days_30",
            "2027-01-19T12:00:00+00:00", NOW.isoformat(),
            3, 13, "west", "fp1",
            Decimal("1.50"), Decimal("3"),
            {"west": (Decimal("1.50"), Decimal("3"))},
            Decimal("5"),
        )
        audit_row = conn.execute(
            "SELECT * FROM audit_log"
            " WHERE event_type = 'warning_acknowledged'"
        ).fetchone()
    assert ack_id == 1
    stored = _stored_ack(db_path, ack_id)
    assert stored["dataset_id"] == dataset_id
    assert stored["contract_version_id"] == 1
    assert stored["column_name"] == "region"
    assert stored["rule"] == "sum_equals"
    assert stored["value"] is None
    assert stored["note"] == "noted"
    assert stored["scope"] == "days_30"
    assert stored["expires_at"] == "2027-01-19T12:00:00+00:00"
    assert stored["created_by_user_id"] == user_id
    assert stored["created_at"] == NOW.isoformat()
    assert stored["observed_count"] == 3
    assert stored["ceiling"] == 13
    assert stored["group_value"] == "west"
    assert stored["rule_fingerprint"] == "fp1"
    assert stored["observed_deviation"] == "1.5"
    assert stored["deviation_bound"] == "3"
    assert stored["deviation_bounds_by_group"] == (
        '{"west": {"observed": "1.5", "bound": "3"}}'
    )
    assert stored["materiality_percent"] == "5"
    assert audit_row["actor_user_id"] == user_id
    assert audit_row["workspace_id"] == workspace_id
    assert audit_row["dataset_id"] == dataset_id
    assert audit_row["summary"] == "Warning group acknowledged"
    metadata = json.loads(audit_row["metadata_json"])
    assert metadata == {
        "acknowledgement_id": ack_id,
        "scope": "days_30",
        "value_specific": False,
        "group_specific": True,
        "has_note": True,
        "observed_count": 3,
        "ceiling": 13,
        "deviation_bounded": True,
        "materiality_set": True,
    }


def test_leaf_direct_null_facts(seeded):
    db_path, user_id, dataset_id, _run_id = seeded
    with ack_core._connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = ack_core._owned_dataset(conn, dataset_id, user_id)
        ack_id = ack_create_insert._insert_acknowledgement(
            conn, dataset_id, user_id, row, "email",
            "pattern", "bad", None, "until_contract_change",
            None, NOW.isoformat(), 1, 11, None, None,
            None, None, None, None,
        )
        audit_row = conn.execute(
            "SELECT * FROM audit_log"
            " WHERE event_type = 'warning_acknowledged'"
        ).fetchone()
    stored = _stored_ack(db_path, ack_id)
    assert stored["observed_deviation"] is None
    assert stored["deviation_bound"] is None
    assert stored["deviation_bounds_by_group"] is None
    assert stored["materiality_percent"] is None
    assert stored["expires_at"] is None
    metadata = json.loads(audit_row["metadata_json"])
    assert metadata["value_specific"] is True
    assert metadata["group_specific"] is False
    assert metadata["has_note"] is False
    assert metadata["deviation_bounded"] is False
    assert metadata["materiality_set"] is False


def test_create_whole_group_round_trip(seeded):
    db_path, user_id, dataset_id, _run_id = seeded
    result = ack_create_perform.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "pattern",
        now=NOW)
    assert result == (1, None)
    stored = _stored_ack(db_path, 1)
    assert stored["observed_count"] == 2
    assert stored["ceiling"] == 12
    assert stored["value"] is None
    assert stored["scope"] == "until_contract_change"
    assert stored["expires_at"] is None


def test_create_value_specific_round_trip(seeded):
    db_path, user_id, dataset_id, _run_id = seeded
    result = ack_create_perform.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "pattern",
        value="bad", scope="days_30", note="known", now=NOW)
    assert result == (1, None)
    stored = _stored_ack(db_path, 1)
    assert stored["observed_count"] == 1
    assert stored["ceiling"] == 11
    assert stored["value"] == "bad"
    assert stored["note"] == "known"
    assert stored["expires_at"] == "2027-01-19T12:00:00+00:00"


def test_create_overlap_refusals(seeded):
    db_path, user_id, dataset_id, _run_id = seeded
    create = ack_create_perform.create_warning_acknowledgement
    assert create(
        db_path, dataset_id, user_id, "email", "pattern",
        now=NOW) == (1, None)
    assert create(
        db_path, dataset_id, user_id, "email", "pattern",
        now=NOW) == (
            None, "That warning is already acknowledged.")
    assert create(
        db_path, dataset_id, user_id, "email", "pattern",
        value="bad", now=NOW) == (
            None,
            "An overlapping acknowledgement already covers "
            "part of that warning group. Revoke it first.")
    assert _ack_count(db_path) == 1


def test_audit_patch_on_resident_governs(seeded, monkeypatch):
    db_path, user_id, dataset_id, _run_id = seeded
    calls = []
    real_audit = ack_create_perform._audit

    def recording_audit(conn, *args, **kwargs):
        calls.append(args)
        return real_audit(conn, *args, **kwargs)

    monkeypatch.setattr(
        ack_create_perform, "_audit", recording_audit)
    result = ack_create_perform.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "pattern",
        now=NOW)
    assert result == (1, None)
    assert [call[0] for call in calls] == [
        "warning_acknowledged"]


def test_converter_patch_on_resident_governs_leaf(
        seeded, monkeypatch):
    db_path, user_id, dataset_id, _run_id = seeded
    monkeypatch.setattr(
        ack_create_perform, "_decimal_text",
        lambda number: "ZZ")
    with ack_core._connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = ack_core._owned_dataset(conn, dataset_id, user_id)
        ack_id = ack_create_insert._insert_acknowledgement(
            conn, dataset_id, user_id, row, "email",
            "pattern", None, None, "until_contract_change",
            None, NOW.isoformat(), 2, 12, None, None,
            Decimal("1.50"), None, None, None,
        )
    stored = _stored_ack(db_path, ack_id)
    assert stored["observed_deviation"] == "ZZ"


def test_insert_patch_on_resident_governs(seeded, monkeypatch):
    db_path, user_id, dataset_id, _run_id = seeded

    def fake_insert(*args, **kwargs):
        return 4242

    monkeypatch.setattr(
        ack_create_perform, "_insert_acknowledgement",
        fake_insert)
    result = ack_create_perform.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "pattern",
        now=NOW)
    assert result == (4242, None)
    assert _ack_count(db_path) == 0


def test_leaf_rebind_does_not_govern(seeded, monkeypatch):
    db_path, user_id, dataset_id, _run_id = seeded

    def fake_insert(*args, **kwargs):
        return 9999

    monkeypatch.setattr(
        ack_create_insert, "_insert_acknowledgement",
        fake_insert)
    result = ack_create_perform.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "pattern",
        now=NOW)
    assert result == (1, None)
    assert _ack_count(db_path) == 1


def test_leaf_bytecode_globals():
    names = {
        instruction.argval
        for instruction in dis.get_instructions(
            ack_create_insert._insert_acknowledgement)
        if instruction.opname in ("LOAD_GLOBAL", "LOAD_NAME")
    }
    assert names == {"_ack_create_perform_module"}


def test_resident_loads_insert_global():
    names = {
        instruction.argval
        for instruction in dis.get_instructions(
            ack_create_perform.create_warning_acknowledgement)
        if instruction.opname == "LOAD_GLOBAL"
    }
    assert "_insert_acknowledgement" in names
