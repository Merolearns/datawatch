"""Track QT pins: matched-count recording lives in the
ack_matched_counts leaf, re-exported identically through
ack_refill, ack_allocation, acks, and store, with behavior
unchanged (matched volume persisted, bounded trend history,
refill credit stamping only on real deliveries)."""

import pickle
import subprocess
import sys
import types

import ack_allocation
import ack_core
import ack_matched_counts
import ack_refill
import acks
import dbconn
import store
import store_init


def test_reexport_identity_chain():
    fn = ack_matched_counts.record_ack_matched_counts
    assert ack_refill.record_ack_matched_counts is fn
    assert ack_allocation.record_ack_matched_counts is fn
    assert acks.record_ack_matched_counts is fn
    assert store.record_ack_matched_counts is fn


def test_module_home():
    fn = ack_matched_counts.record_ack_matched_counts
    assert fn.__module__ == "ack_matched_counts"


def test_leaf_collaborator_identity():
    assert ack_matched_counts._connect is dbconn.connect
    assert ack_matched_counts._connect is ack_core._connect
    assert ack_matched_counts._utc_now is ack_core._utc_now
    assert (
        ack_matched_counts.ACK_MATCHED_HISTORY_KEEP
        == ack_core.ACK_MATCHED_HISTORY_KEEP
    )
    assert (
        ack_refill.ACK_MATCHED_HISTORY_KEEP
        == ack_core.ACK_MATCHED_HISTORY_KEEP
    )


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matched_counts\n"
        "for name in ('ack_refill', 'ack_allocation', 'acks',"
        " 'store'):\n"
        "    assert name not in sys.modules, name\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    fn = ack_matched_counts.record_ack_matched_counts
    assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    payload = (
        b"\x80\x02cack_refill\nrecord_ack_matched_counts\nq\x00."
    )
    fn = pickle.loads(payload)
    assert fn is ack_matched_counts.record_ack_matched_counts


def _seeded_db(tmp_path):
    db_path = str(tmp_path / "qt.db")
    store_init.init_db(db_path)
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO datasets"
            " (id, user_id, name, contract_json, created_at)"
            " VALUES (1, 1, 'ds', '{}', '2026-01-01T00:00:00')"
        )
        conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (id, dataset_id, column_name, rule, scope,"
            "  created_at)"
            " VALUES (1, 1, 'amount', 'required', 'observed',"
            "         '2026-01-01T00:00:00')"
        )
    return db_path


def _matcher(matched=7, credited=(1,)):
    return types.SimpleNamespace(
        ack_info={1: {"matched": matched}},
        refill_credited=list(credited),
    )


def test_record_round_trip_delivery_stamps_refill(tmp_path):
    db_path = _seeded_db(tmp_path)
    ack_matched_counts.record_ack_matched_counts(
        db_path, _matcher(), run_id=42, delivery=True
    )
    with dbconn.connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_matched_count, last_matched_run_id,"
            " last_refill_at FROM warning_acknowledgements"
            " WHERE id = 1"
        ).fetchone()
        history = conn.execute(
            "SELECT run_id, matched_count"
            " FROM ack_matched_history"
            " WHERE acknowledgement_id = 1"
        ).fetchall()
        slots = conn.execute(
            "SELECT column_name, rule, queue_time"
            " FROM ack_refill_slots WHERE dataset_id = 1"
        ).fetchall()
    assert row["last_matched_count"] == 7
    assert row["last_matched_run_id"] == 42
    assert row["last_refill_at"]
    assert [(h["run_id"], h["matched_count"]) for h in history] == [
        (42, 7)
    ]
    assert len(slots) == 1
    assert slots[0]["column_name"] == "amount"
    assert slots[0]["rule"] == "required"
    assert slots[0]["queue_time"] == row["last_refill_at"]


def test_record_recheck_never_stamps_refill(tmp_path):
    db_path = _seeded_db(tmp_path)
    ack_matched_counts.record_ack_matched_counts(
        db_path, _matcher(matched=3), run_id=9, delivery=False
    )
    with dbconn.connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_matched_count, last_refill_at"
            " FROM warning_acknowledgements WHERE id = 1"
        ).fetchone()
        slot_count = conn.execute(
            "SELECT COUNT(*) AS n FROM ack_refill_slots"
        ).fetchone()["n"]
    assert row["last_matched_count"] == 3
    assert row["last_refill_at"] is None
    assert slot_count == 0


def test_record_empty_info_is_noop(tmp_path):
    db_path = _seeded_db(tmp_path)
    ack_matched_counts.record_ack_matched_counts(
        db_path, types.SimpleNamespace(ack_info={}), run_id=1
    )
    ack_matched_counts.record_ack_matched_counts(
        db_path, types.SimpleNamespace(), run_id=1
    )
    with dbconn.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM ack_matched_history"
        ).fetchone()["n"]
        row = conn.execute(
            "SELECT last_matched_count"
            " FROM warning_acknowledgements WHERE id = 1"
        ).fetchone()
    assert count == 0
    assert row["last_matched_count"] is None


def test_patch_seam_leaf_keep_governs(tmp_path, monkeypatch):
    db_path = _seeded_db(tmp_path)
    monkeypatch.setattr(
        ack_matched_counts, "ACK_MATCHED_HISTORY_KEEP", 3
    )
    for run_id in range(1, 7):
        ack_matched_counts.record_ack_matched_counts(
            db_path, _matcher(credited=()), run_id=run_id,
            delivery=True,
        )
    with dbconn.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM ack_matched_history"
            " WHERE acknowledgement_id = 1"
        ).fetchone()["n"]
    assert count == 3


def test_patch_seam_resident_keep_does_not_govern(
    tmp_path, monkeypatch
):
    # The retained binding on ack_refill is namespace only; the
    # leaf reads its own binding (zero pre-existing patch sites,
    # grep-verified). Patch ack_matched_counts instead.
    db_path = _seeded_db(tmp_path)
    monkeypatch.setattr(
        ack_refill, "ACK_MATCHED_HISTORY_KEEP", 3
    )
    for run_id in range(1, 7):
        ack_matched_counts.record_ack_matched_counts(
            db_path, _matcher(credited=()), run_id=run_id,
            delivery=True,
        )
    with dbconn.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM ack_matched_history"
            " WHERE acknowledgement_id = 1"
        ).fetchone()["n"]
    assert count == 6


def test_history_pruned_to_keep_bound(tmp_path):
    db_path = _seeded_db(tmp_path)
    keep = ack_core.ACK_MATCHED_HISTORY_KEEP
    for run_id in range(1, keep + 6):
        ack_matched_counts.record_ack_matched_counts(
            db_path, _matcher(credited=()), run_id=run_id,
            delivery=True,
        )
    with dbconn.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT run_id FROM ack_matched_history"
            " WHERE acknowledgement_id = 1 ORDER BY run_id"
        ).fetchall()
    assert len(rows) == keep
    assert rows[0]["run_id"] == 6
    assert rows[-1]["run_id"] == keep + 5
