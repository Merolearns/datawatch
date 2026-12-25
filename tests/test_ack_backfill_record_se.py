"""Track SE pins: the backfill record phase lives in
ack_backfill_record, ack_backfill re-exports it, and the
backfill loop calls it through the leaf module object.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal

import ack_backfill
import ack_backfill_record
import ack_core
import ack_review
import audit
import store
import timeutil


def _db(tmp_path):
    db_path = str(tmp_path / "se.db")
    store.init_db(db_path)
    return db_path


def _seed(db_path, review_deadline=None):
    conn = ack_core._connect(db_path)
    try:
        conn.execute(
            "INSERT INTO users (username, password_hash,"
            " created_at) VALUES ('se_user', 'hash',"
            " '2026-01-01T00:00:00+00:00')"
        )
        user_id = conn.execute(
            "SELECT id FROM users WHERE username = 'se_user'"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO datasets (user_id, name,"
            " contract_json, created_at) VALUES (?, 'se data',"
            " '{}', '2026-01-01T00:00:00+00:00')",
            (user_id,),
        )
        dataset_id = conn.execute(
            "SELECT id FROM datasets WHERE name = 'se data'"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, column_name, rule, scope, created_at,"
            " review_deadline_at, review_basis)"
            " VALUES (?, 'amount', 'sum_equals', 'always',"
            " '2026-01-01T00:00:00+00:00', ?, ?)",
            (dataset_id, review_deadline,
             "basis text" if review_deadline else None),
        )
        ack_id = conn.execute(
            "SELECT id FROM warning_acknowledgements"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()["id"]
        conn.commit()
    finally:
        conn.close()
    return user_id, dataset_id, ack_id


def _ack_row(db_path, ack_id):
    conn = ack_core._connect(db_path)
    try:
        return conn.execute(
            "SELECT a.*, d.user_id, d.workspace_id,"
            " d.name AS dataset_name"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.id = ?",
            (ack_id,),
        ).fetchone()
    finally:
        conn.close()


def _record(db_path, ack_id, **overrides):
    ack = _ack_row(db_path, ack_id)
    kwargs = dict(
        conn=None, ack=ack, ack_id=ack_id, run_id=7,
        now_dt=datetime(2026, 6, 1, tzinfo=timezone.utc),
        observed_count=3, ceiling=10,
        observed_deviation=Decimal("1.5"),
        deviation_bound=Decimal("3"),
        bounds_by_group=None,
        provisional_basis='{"kind": "se"}',
        provisional_until="2026-07-01T00:00:00+00:00",
        numeric=True,
    )
    kwargs.update(overrides)
    conn = ack_core._connect(db_path)
    try:
        kwargs["conn"] = conn
        result = ack_backfill_record.record_backfill(**kwargs)
        conn.commit()
        return result
    finally:
        conn.close()


def test_reexport_identity():
    assert (
        ack_backfill.record_backfill
        is ack_backfill_record.record_backfill
    )
    assert (
        ack_backfill._ack_backfill_record_module
        is ack_backfill_record
    )


def test_module_home():
    assert (
        ack_backfill_record.record_backfill.__module__
        == "ack_backfill_record"
    )


def test_collaborator_identity():
    assert (
        ack_backfill_record._decimal_text
        is ack_core._decimal_text
    )
    assert (
        ack_backfill_record._record_snapshot_history
        is ack_review._record_snapshot_history
    )
    assert ack_backfill_record._audit is audit._audit


def test_public_function_home_unchanged():
    assert (
        ack_backfill.backfill_legacy_acknowledgements.__module__
        == "ack_backfill"
    )
    assert (
        store.backfill_legacy_acknowledgements
        is ack_backfill.backfill_legacy_acknowledgements
    )


def test_leaf_isolation_subprocess():
    out = subprocess.run(
        [sys.executable, "-c",
         "import sys; import ack_backfill_record;"
         " bad = [m for m in ('ack_backfill', 'ack_lifecycle',"
         " 'acks', 'store') if m in sys.modules];"
         " sys.exit(1 if bad else 0)"],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        ack_backfill_record.record_backfill, protocol=2
    )
    assert pickle.loads(blob) is ack_backfill_record.record_backfill


def test_record_round_trip(tmp_path):
    db_path = _db(tmp_path)
    _, dataset_id, ack_id = _seed(db_path)
    entry = _record(db_path, ack_id)
    assert entry == {
        "id": ack_id,
        "dataset_id": dataset_id,
        "dataset_name": "se data",
        "column_name": "amount",
        "rule": "sum_equals",
        "observed_count": 3,
        "ceiling": 10,
        "deviation_bound": ack_core._decimal_text(Decimal("3")),
        "provisional_until": "2026-07-01T00:00:00+00:00",
    }
    conn = ack_core._connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM warning_acknowledgements WHERE id = ?",
            (ack_id,),
        ).fetchone()
        assert row["observed_count"] == 3
        assert row["ceiling"] == 10
        assert row["observed_deviation"] == "1.5"
        assert row["deviation_bound"] == "3"
        assert row["backfilled_at"] == "2026-06-01T00:00:00+00:00"
        assert (
            row["backfill_provisional_until"]
            == "2026-07-01T00:00:00+00:00"
        )
        assert row["provisional_basis"] == '{"kind": "se"}'
        history = conn.execute(
            "SELECT kind, event FROM ack_snapshot_history"
            " WHERE acknowledgement_id = ? ORDER BY id",
            (ack_id,),
        ).fetchall()
        assert [(h["kind"], h["event"]) for h in history] == [
            ("provisional", "provisional_recorded"),
        ]
        audits = conn.execute(
            "SELECT event_type FROM audit_log"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
        assert [a["event_type"] for a in audits] == [
            "warning_acknowledgement_backfilled",
        ]
    finally:
        conn.close()


def test_record_clears_review_deadline(tmp_path):
    db_path = _db(tmp_path)
    _, _, ack_id = _seed(
        db_path, review_deadline="2026-05-01T00:00:00+00:00"
    )
    entry = _record(db_path, ack_id)
    assert entry is not None
    conn = ack_core._connect(db_path)
    try:
        row = conn.execute(
            "SELECT review_deadline_at, review_basis"
            " FROM warning_acknowledgements WHERE id = ?",
            (ack_id,),
        ).fetchone()
        assert row["review_deadline_at"] is None
        assert row["review_basis"] is None
        history = conn.execute(
            "SELECT kind, event FROM ack_snapshot_history"
            " WHERE acknowledgement_id = ? ORDER BY id",
            (ack_id,),
        ).fetchall()
        assert [(h["kind"], h["event"]) for h in history] == [
            ("provisional", "provisional_recorded"),
            ("review", "review_deadline_cleared"),
        ]
    finally:
        conn.close()


def test_second_record_loses(tmp_path):
    db_path = _db(tmp_path)
    _, _, ack_id = _seed(db_path)
    assert _record(db_path, ack_id) is not None
    # Guards are now recorded, so the conditional update
    # matches no row and the leaf reports None.
    assert _record(db_path, ack_id) is None


def test_revoked_record_loses(tmp_path):
    db_path = _db(tmp_path)
    _, _, ack_id = _seed(db_path)
    conn = ack_core._connect(db_path)
    try:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET revoked_at = '2026-05-01T00:00:00+00:00'"
            " WHERE id = ?",
            (ack_id,),
        )
        conn.commit()
    finally:
        conn.close()
    assert _record(db_path, ack_id) is None


class _Matcher:
    def __init__(self, ack_info):
        self.ack_info = ack_info


def test_resident_calls_leaf_through_module_object(
    tmp_path, monkeypatch
):
    db_path = _db(tmp_path)
    _, _, ack_id = _seed(db_path)
    sentinel = {"id": ack_id, "sentinel": True}
    monkeypatch.setattr(
        ack_backfill_record, "record_backfill",
        lambda *a, **k: sentinel,
    )
    matcher = _Matcher({ack_id: {"legacy": True, "matched": 2}})
    result = ack_backfill.backfill_legacy_acknowledgements(
        db_path, matcher, run_id=7,
        now=timeutil.utc_now(),
    )
    assert result == [sentinel]


def test_facade_patch_does_not_reach_resident(
    tmp_path, monkeypatch
):
    db_path = _db(tmp_path)
    _, _, ack_id = _seed(db_path)
    monkeypatch.setattr(
        ack_backfill, "record_backfill",
        lambda *a, **k: {"id": ack_id, "sentinel": True},
    )
    matcher = _Matcher({ack_id: {"legacy": True, "matched": 2}})
    result = ack_backfill.backfill_legacy_acknowledgements(
        db_path, matcher, run_id=7,
        now=timeutil.utc_now(),
    )
    assert len(result) == 1
    assert "sentinel" not in result[0]
    assert result[0]["id"] == ack_id
    assert result[0]["observed_count"] == 2
