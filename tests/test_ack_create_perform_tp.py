"""Track TP pins: create_warning_acknowledgement lives in
ack_create_perform.py; ack_create re-exports it so every
existing caller is unchanged. Behavior round trips run on a
seeded temporary database; patch pins state the asymmetry
exactly (patch the leaf for the body, the canonical homes
for the helpers).
"""

import dis
import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import ack_core
import ack_create
import ack_create_perform
import ack_create_sections
import ack_create_validate
import ack_deviation_bounds
import acks
import dataset_crud
import dbconn
import store
import store_init
import users_settings

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

CONTRACT = {
    "columns": [
        {
            "name": "email", "type": "string", "required": True,
            "severity": "warning",
        },
        {"name": "age", "type": "integer", "severity": "warning"},
    ]
}


def _fill(conn, table, wanted):
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    row = {}
    for col in cols:
        name = col["name"]
        if name in wanted:
            row[name] = wanted[name]
        elif col["pk"]:
            continue
        elif col["notnull"] and col["dflt_value"] is None:
            typ = col["type"] or ""
            row[name] = 0 if "INT" in typ else (0.0 if "REAL" in typ else "")
    keys = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    cur = conn.execute(
        f"INSERT INTO {table} ({keys}) VALUES ({marks})",
        tuple(row.values()),
    )
    return cur.lastrowid


@pytest.fixture()
def seeded(tmp_path):
    db_path = str(tmp_path / "tp.db")
    store_init.init_db(db_path)
    user_id = users_settings.create_user(db_path, "tp_user", "hash")

    def make_dataset():
        dataset_id = dataset_crud.create_dataset(
            db_path, user_id, "TP DS", CONTRACT
        )
        conn = dbconn.connect(db_path)
        run_id = _fill(conn, "runs", {
            "dataset_id": dataset_id,
            "created_at": "2026-12-26T00:00:00+00:00",
            "violation_metadata_json": None,
        })
        for value in ("a@example.com", "b@example.com"):
            _fill(conn, "violations", {
                "run_id": run_id, "column_name": "email",
                "rule": "required", "severity": "warning",
                "value": value,
            })
        conn.commit()
        conn.close()
        return dataset_id, run_id

    return db_path, user_id, make_dataset


def test_identity_at_every_hop():
    leaf_fn = ack_create_perform.create_warning_acknowledgement
    assert ack_create.create_warning_acknowledgement is leaf_fn
    assert acks.create_warning_acknowledgement is leaf_fn
    assert store.create_warning_acknowledgement is leaf_fn


def test_module_home():
    assert (
        ack_create_perform.create_warning_acknowledgement.__module__
        == "ack_create_perform"
    )


def test_collaborator_identity():
    assert (
        ack_create_perform._validate_ack_request
        is ack_create_validate._validate_ack_request
        is ack_create._validate_ack_request
    )
    assert (
        ack_create_perform._bind_ack_rule
        is ack_create_validate._bind_ack_rule
        is ack_create._bind_ack_rule
    )
    assert (
        ack_create_perform._observed_ack_volume
        is ack_create_sections._observed_ack_volume
        is ack_create._observed_ack_volume
    )
    assert (
        ack_create_perform._ack_overlap_error
        is ack_create_sections._ack_overlap_error
        is ack_create._ack_overlap_error
    )
    assert (
        ack_create_perform._ack_deviation_bounds
        is ack_deviation_bounds._ack_deviation_bounds
        is ack_create._ack_deviation_bounds
    )
    assert ack_create_perform._connect is ack_core._connect
    assert ack_create_perform._owned_dataset is ack_core._owned_dataset


def test_every_loaded_global_resolves_in_leaf():
    fn = ack_create_perform.create_warning_acknowledgement
    loaded = {
        ins.argval
        for ins in dis.get_instructions(fn)
        if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME")
    }
    assert loaded
    for name in loaded:
        assert name in fn.__globals__, name


def test_leaf_isolation_subprocess():
    code = (
        "import sys, ack_create_perform;"
        " assert 'ack_create' not in sys.modules;"
        " assert 'acks' not in sys.modules;"
        " assert 'store' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol2():
    fn = ack_create_perform.create_warning_acknowledgement
    assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_old_path_pickle_resolves_through_reexport():
    fn = ack_create_perform.create_warning_acknowledgement
    original = fn.__module__
    fn.__module__ = "ack_create"
    try:
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is ack_create.create_warning_acknowledgement


def test_create_success_round_trip(seeded):
    db_path, user_id, make_dataset = seeded
    dataset_id, _run_id = make_dataset()
    conn = dbconn.connect(db_path)
    audit_before = conn.execute(
        "SELECT COUNT(*) FROM audit_log"
    ).fetchone()[0]
    conn.close()
    ack_id, error = ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required",
        note=" known ", now=NOW,
    )
    assert error is None
    assert ack_id == 1
    conn = dbconn.connect(db_path)
    row = conn.execute(
        "SELECT * FROM warning_acknowledgements WHERE id = ?",
        (ack_id,),
    ).fetchone()
    audit_after = conn.execute(
        "SELECT COUNT(*) FROM audit_log"
    ).fetchone()[0]
    conn.close()
    assert row["column_name"] == "email"
    assert row["rule"] == "required"
    assert row["value"] is None
    assert row["note"] == "known"
    assert row["scope"] == "until_contract_change"
    assert row["expires_at"] is None
    assert row["observed_count"] == 2
    assert row["ceiling"] == 12
    assert row["created_at"] == NOW.isoformat()
    assert row["created_by_user_id"] == user_id
    assert audit_after == audit_before + 1


@pytest.mark.parametrize("scope", ["days_30", "next_delivery"])
def test_create_scoped_expiry(seeded, scope):
    db_path, user_id, make_dataset = seeded
    dataset_id, _run_id = make_dataset()
    ack_id, error = ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required",
        scope=scope, now=NOW,
    )
    assert error is None
    conn = dbconn.connect(db_path)
    row = conn.execute(
        "SELECT expires_at FROM warning_acknowledgements WHERE id = ?",
        (ack_id,),
    ).fetchone()
    conn.close()
    assert row["expires_at"] == (NOW + timedelta(days=30)).isoformat()


def test_duplicate_exact_error(seeded):
    db_path, user_id, make_dataset = seeded
    dataset_id, _run_id = make_dataset()
    ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required", now=NOW
    )
    ack_id, error = ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required", now=NOW
    )
    assert ack_id is None
    assert error == "That warning is already acknowledged."


def test_overlap_value_exact_error(seeded):
    db_path, user_id, make_dataset = seeded
    dataset_id, _run_id = make_dataset()
    ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required", now=NOW
    )
    ack_id, error = ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required",
        value="a@example.com", now=NOW,
    )
    assert ack_id is None
    assert error == (
        "An overlapping acknowledgement already covers part of "
        "that warning group. Revoke it first."
    )


def test_refusal_strings(seeded):
    db_path, user_id, make_dataset = seeded
    dataset_id, run_id = make_dataset()
    create = ack_create.create_warning_acknowledgement
    assert create(
        db_path, dataset_id, user_id, "email", "required",
        scope="forever", now=NOW,
    ) == (None, "Pick how long the acknowledgement lasts.")
    assert create(
        db_path, 99999, user_id, "email", "required", now=NOW
    ) == (None, "Dataset not found.")
    assert create(
        db_path, dataset_id, 99999, "email", "required", now=NOW
    ) == (None, "Dataset not found.")
    assert create(
        db_path, dataset_id, user_id, "email", "required",
        note="x" * 501, now=NOW,
    ) == (None, "Notes can have up to 500 characters.")
    assert create(
        db_path, dataset_id, user_id, "age", "required", now=NOW
    ) == (
        None,
        "That warning was not on the latest run, so it cannot "
        "be acknowledged yet.",
    )
    assert create(
        db_path, dataset_id, user_id, "email", "required",
        run_id=run_id + 5, now=NOW,
    ) == (
        None,
        "A newer run has arrived since this warning list. "
        "Review the latest run before acknowledging.",
    )
    assert create(
        db_path, dataset_id, user_id, "email", "required",
        materiality_percent="5", now=NOW,
    ) == (
        None,
        "A materiality percentage only applies to numeric "
        "aggregate warnings (a sum, balance, total band, or "
        "group sum).",
    )


def test_leaf_helper_patch_governs_body(seeded, monkeypatch):
    db_path, user_id, make_dataset = seeded
    dataset_id, _run_id = make_dataset()

    def sentinel(*args):
        return None, None, None, "sentinel volume error"

    monkeypatch.setattr(
        ack_create_perform, "_observed_ack_volume", sentinel
    )
    assert ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required", now=NOW
    ) == (None, "sentinel volume error")


def test_facade_helper_patch_does_not_govern(seeded, monkeypatch):
    db_path, user_id, make_dataset = seeded
    dataset_id, _run_id = make_dataset()

    def sentinel(*args):
        return None, None, None, "sentinel volume error"

    monkeypatch.setattr(ack_create, "_observed_ack_volume", sentinel)
    ack_id, error = ack_create.create_warning_acknowledgement(
        db_path, dataset_id, user_id, "email", "required", now=NOW
    )
    assert error is None
    assert ack_id is not None


def test_function_patch_asymmetry(seeded, monkeypatch):
    leaf_fn = ack_create_perform.create_warning_acknowledgement

    def fake(*args, **kwargs):
        return 4242, None

    monkeypatch.setattr(ack_create, "create_warning_acknowledgement", fake)
    assert ack_create.create_warning_acknowledgement is fake
    assert ack_create_perform.create_warning_acknowledgement is leaf_fn
    monkeypatch.undo()
    monkeypatch.setattr(
        ack_create_perform, "create_warning_acknowledgement", fake
    )
    assert ack_create_perform.create_warning_acknowledgement is fake
    assert ack_create.create_warning_acknowledgement is leaf_fn
