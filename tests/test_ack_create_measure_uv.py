"""Track UV pins: the observation measure phase of
create_warning_acknowledgement lives in
ack_create_measure.py as _measure_ack_observations;
ack_create_perform binds it and calls it at the exact
original position, and the leaf resolves the three
helpers (_observed_ack_volume, _ack_deviation_bounds,
_ack_overlap_error) through the ack_create_perform
module object at call time, so the track TP helper
patch seams govern the phase exactly as before.
"""

import dis
import pickle
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import ack_create
import ack_create_measure
import ack_create_perform
import ack_create_sections
import monitor
import store

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)

CONTRACT = {
    "name": "uv",
    "columns": [
        {
            "name": "amount", "type": "number", "required": True,
            "unique": False, "min": None, "max": 100,
            "pattern": None, "allowed": None, "severity": "warning",
        },
        {
            "name": "label", "type": "string", "required": True,
            "unique": False, "min": None, "max": None,
            "pattern": None, "allowed": None,
        },
    ],
}


def _seed(tmp_path):
    db = str(tmp_path / "uv.db")
    store.init_db(db)
    uid = store.create_user(db, "uv_user", "hash")
    ds = store.create_dataset(db, uid, "uv ds", CONTRACT)
    dataset = store.get_dataset(db, ds)
    run_id, _ = monitor.execute_run(
        db, dataset, "amount,label\n150,a\n250,b\n80,c\n", "f.csv"
    )
    return db, uid, ds, run_id


def _ack_row(db, ack_id):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM warning_acknowledgements WHERE id = ?",
            (ack_id,),
        ).fetchone()
        return dict(row) if row else None


def test_leaf_identity_and_module_home():
    assert (
        ack_create_perform._measure_ack_observations
        is ack_create_measure._measure_ack_observations
    )
    assert (
        ack_create_measure._measure_ack_observations.__module__
        == "ack_create_measure"
    )


def test_creation_identity_chain_unchanged():
    fn = ack_create_perform.create_warning_acknowledgement
    assert ack_create.create_warning_acknowledgement is fn
    assert store.create_warning_acknowledgement is fn
    assert fn.__module__ == "ack_create_perform"


def test_leaf_import_loads_neither_facades_nor_store():
    code = (
        "import sys\n"
        "import ack_create_measure\n"
        "assert 'ack_create_perform' in sys.modules\n"
        "for name in ('ack_create', 'acks', 'store'):\n"
        "    assert name not in sys.modules, name\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_both_import_orders_work():
    for first, second in (
        ("ack_create_measure", "ack_create_perform"),
        ("ack_create_perform", "ack_create_measure"),
    ):
        code = (
            f"import {first}\n"
            f"import {second}\n"
            "import ack_create_measure, ack_create_perform\n"
            "assert (ack_create_perform._measure_ack_observations\n"
            "        is ack_create_measure._measure_ack_observations)\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(
        ack_create_measure._measure_ack_observations, protocol=2
    )
    restored = pickle.loads(blob)
    assert restored is ack_create_measure._measure_ack_observations


def test_pickle_by_leaf_path_in_fresh_subprocess():
    code = (
        "import pickle\n"
        "import ack_create_measure\n"
        "blob = pickle.dumps(\n"
        "    ack_create_measure._measure_ack_observations,\n"
        "    protocol=2)\n"
        "assert (pickle.loads(blob)\n"
        "        is ack_create_measure._measure_ack_observations)\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_direct_leaf_measure_round_trip(tmp_path):
    db, uid, ds, _run_id = _seed(tmp_path)
    dataset = store.get_dataset(db, ds)
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        result = ack_create_measure._measure_ack_observations(
            conn, ds, None, "amount", "range", None, None, None,
            dataset["current_contract_version_id"],
            NOW.isoformat(),
        )
    observed, ceiling, deviation, bound, by_group, error = result
    assert error is None
    assert observed == 2
    assert ceiling == 12
    assert deviation is None
    assert bound is None
    assert by_group is None


def test_create_round_trip_through_measure(tmp_path):
    db, uid, ds, _run_id = _seed(tmp_path)
    create = ack_create_perform.create_warning_acknowledgement
    ack_id, error = create(db, ds, uid, "amount", "range", now=NOW)
    assert error is None
    row = _ack_row(db, ack_id)
    assert row["observed_count"] == 2
    assert row["ceiling"] == 12
    assert row["column_name"] == "amount"
    assert row["rule"] == "range"
    # Overlap refusal comes from the moved phase, exact text.
    again, error = create(db, ds, uid, "amount", "range", now=NOW)
    assert again is None
    assert error == "That warning is already acknowledged."
    partial, error = create(
        db, ds, uid, "amount", "range", value="150", now=NOW
    )
    assert partial is None
    assert error == (
        "An overlapping acknowledgement already covers part of "
        "that warning group. Revoke it first."
    )


def test_create_value_specific_round_trip(tmp_path):
    db, uid, ds, _run_id = _seed(tmp_path)
    create = ack_create_perform.create_warning_acknowledgement
    ack_id, error = create(
        db, ds, uid, "amount", "range", value="250",
        scope="days_30", now=NOW,
    )
    assert error is None
    row = _ack_row(db, ack_id)
    assert row["value"] == "250"
    assert row["observed_count"] == 1
    assert row["expires_at"] == "2027-01-19T12:00:00+00:00"


def test_helper_patch_on_resident_governs_measure(monkeypatch, tmp_path):
    db, uid, ds, _run_id = _seed(tmp_path)
    sentinel_error = "sentinel volume refusal"

    def fake_volume(*args, **kwargs):
        return None, None, None, sentinel_error

    monkeypatch.setattr(
        ack_create_perform, "_observed_ack_volume", fake_volume
    )
    result = ack_create_perform.create_warning_acknowledgement(
        db, ds, uid, "amount", "range", now=NOW
    )
    assert result == (None, sentinel_error)


def test_helper_identity_through_resident():
    assert (
        ack_create_perform._observed_ack_volume
        is ack_create_sections._observed_ack_volume
    )
    assert (
        ack_create_perform._ack_overlap_error
        is ack_create_sections._ack_overlap_error
    )


def test_resident_measure_binding_governs(monkeypatch, tmp_path):
    db, uid, ds, _run_id = _seed(tmp_path)

    def fake_measure(*args, **kwargs):
        return None, None, None, None, None, "sentinel measure refusal"

    monkeypatch.setattr(
        ack_create_perform, "_measure_ack_observations", fake_measure
    )
    result = ack_create_perform.create_warning_acknowledgement(
        db, ds, uid, "amount", "range", now=NOW
    )
    assert result == (None, "sentinel measure refusal")


def test_leaf_attribute_rebind_does_not_govern(monkeypatch, tmp_path):
    db, uid, ds, _run_id = _seed(tmp_path)

    def fake_measure(*args, **kwargs):
        raise AssertionError("leaf rebind must not be called")

    monkeypatch.setattr(
        ack_create_measure, "_measure_ack_observations", fake_measure
    )
    ack_id, error = ack_create_perform.create_warning_acknowledgement(
        db, ds, uid, "amount", "range", now=NOW
    )
    assert error is None
    assert ack_id is not None


def test_resident_bytecode_globals_resolve():
    names = {
        ins.argval
        for ins in dis.get_instructions(
            ack_create_perform.create_warning_acknowledgement
        )
        if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME")
    }
    assert "_measure_ack_observations" in names
    for name in names:
        assert name in vars(ack_create_perform), name


def test_leaf_bytecode_globals_resolve():
    names = {
        ins.argval
        for ins in dis.get_instructions(
            ack_create_measure._measure_ack_observations
        )
        if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME")
    }
    assert names == {"_ack_create_perform_module"}
