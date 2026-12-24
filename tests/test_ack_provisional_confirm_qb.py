"""Track QB: provisional lookup and confirm in ack_provisional_confirm.

The shared provisional lookup and the confirm action moved from
ack_provisional.py into the ack_provisional_confirm leaf.
ack_provisional re-exports both names identically, and the
resident adjust and rollback actions keep calling the lookup
through that re-export. These pins lock the identity chain, the
leaf isolation, the pickle paths, and the confirm round trip.
"""

import inspect
import pickle
import subprocess
import sys
from datetime import timedelta

import ack_core
import ack_lifecycle
import ack_matcher
import ack_provisional
import ack_provisional_confirm as leaf
import ack_review
import audit
import store
import timeutil

MOVED = ("_provisional_ack", "confirm_backfill_acknowledgement")


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(ack_provisional, name) is getattr(leaf, name), name
        assert getattr(ack_lifecycle, name) is getattr(leaf, name), name


def test_leaf_collaborators_are_canonical():
    assert leaf._connect is ack_core._connect
    assert leaf._owned_dataset is ack_core._owned_dataset
    assert leaf._ack_is_active is ack_matcher._ack_is_active
    assert leaf._record_snapshot_history is (
        ack_review._record_snapshot_history
    )
    assert leaf._audit is audit._audit
    assert leaf.timeutil is timeutil


def test_leaf_does_not_import_ack_provisional():
    code = (
        "import sys; import ack_provisional_confirm; "
        "assert 'ack_provisional' not in sys.modules, "
        "sorted(m for m in sys.modules if 'provisional' in m)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_signatures_match():
    for name in MOVED:
        assert inspect.signature(getattr(leaf, name)) == inspect.signature(
            getattr(ack_provisional, name)
        ), name
    params = list(
        inspect.signature(leaf.confirm_backfill_acknowledgement).parameters
    )
    assert params == ["db_path", "ack_id", "dataset_id", "user_id", "now"]


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(leaf, name)
        assert fn.__module__ == "ack_provisional_confirm"
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        payload = ("cack_provisional\n" + name + "\n.").encode()
        assert pickle.loads(payload) is getattr(leaf, name)


def _seed_provisional_ack(db_path, provisional=True):
    user_id = store.create_user(db_path, "qb_user", "hash")
    dataset_id = store.create_dataset(
        db_path, user_id, "QB Dataset",
        {"columns": [{"name": "amount", "type": "number"}]},
    )
    now = timeutil.utc_now()
    now_iso = now.isoformat()
    until = (
        (now + timedelta(days=7)).isoformat() if provisional else None
    )
    with ack_core._connect(db_path) as conn:
        version_id = conn.execute(
            "SELECT current_contract_version_id FROM datasets"
            " WHERE id = ?",
            (dataset_id,),
        ).fetchone()[0]
        cursor = conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, contract_version_id, column_name, rule,"
            " scope, created_by_user_id, created_at, ceiling,"
            " provisional_basis, backfill_provisional_until,"
            " backfilled_at)"
            " VALUES (?, ?, 'amount', 'range',"
            " 'until_contract_change', ?, ?, 5, 'recorded basis',"
            " ?, ?)",
            (dataset_id, version_id, user_id, now_iso, until, now_iso),
        )
        ack_id = cursor.lastrowid
    return user_id, dataset_id, ack_id, now


def _ack_row(db_path, ack_id):
    with ack_core._connect(db_path) as conn:
        return dict(
            conn.execute(
                "SELECT * FROM warning_acknowledgements WHERE id = ?",
                (ack_id,),
            ).fetchone()
        )


def test_confirm_round_trip_through_reexport(tmp_path):
    db_path = str(tmp_path / "qb.db")
    store.init_db(db_path)
    user_id, dataset_id, ack_id, now = _seed_provisional_ack(db_path)
    ok, error = ack_provisional.confirm_backfill_acknowledgement(
        db_path, ack_id, dataset_id, user_id, now=now
    )
    assert (ok, error) == (True, None)
    row = _ack_row(db_path, ack_id)
    assert row["backfill_provisional_until"] is None
    assert row["backfill_confirmed_at"] == now.isoformat()
    assert row["ceiling"] == 5
    with ack_core._connect(db_path) as conn:
        events = conn.execute(
            "SELECT kind, event FROM ack_snapshot_history"
            " WHERE acknowledgement_id = ?",
            (ack_id,),
        ).fetchall()
    assert [tuple(e) for e in events] == [
        ("provisional", "provisional_confirmed")
    ]
    # A second confirm now reports there is nothing provisional
    # left to review, with the exact original wording.
    ok, error = ack_provisional.confirm_backfill_acknowledgement(
        db_path, ack_id, dataset_id, user_id, now=now
    )
    assert (ok, error) == (
        False,
        "That acknowledgement has no provisional recorded "
        "limits to review.",
    )


def test_confirm_round_trip_through_leaf(tmp_path):
    db_path = str(tmp_path / "qb.db")
    store.init_db(db_path)
    user_id, dataset_id, ack_id, now = _seed_provisional_ack(db_path)
    ok, error = leaf.confirm_backfill_acknowledgement(
        db_path, ack_id, dataset_id, user_id, now=now
    )
    assert (ok, error) == (True, None)
    assert _ack_row(db_path, ack_id)["backfill_confirmed_at"] == (
        now.isoformat()
    )


def test_confirm_error_paths(tmp_path):
    db_path = str(tmp_path / "qb.db")
    store.init_db(db_path)
    user_id, dataset_id, ack_id, now = _seed_provisional_ack(db_path)
    # Another user does not own the dataset.
    other_id = store.create_user(db_path, "qb_other", "hash")
    ok, error = leaf.confirm_backfill_acknowledgement(
        db_path, ack_id, dataset_id, other_id, now=now
    )
    assert (ok, error) == (False, "Dataset not found.")
    # A missing acknowledgement reads as no longer active.
    ok, error = leaf.confirm_backfill_acknowledgement(
        db_path, ack_id + 999, dataset_id, user_id, now=now
    )
    assert (ok, error) == (
        False, "That acknowledgement is no longer active."
    )


def test_confirm_non_provisional_ack_rejected(tmp_path):
    db_path = str(tmp_path / "qb.db")
    store.init_db(db_path)
    user_id, dataset_id, ack_id, now = _seed_provisional_ack(
        db_path, provisional=False
    )
    ok, error = leaf.confirm_backfill_acknowledgement(
        db_path, ack_id, dataset_id, user_id, now=now
    )
    assert (ok, error) == (
        False,
        "That acknowledgement has no provisional recorded "
        "limits to review.",
    )
    assert _ack_row(db_path, ack_id)["backfill_confirmed_at"] is None


def test_resident_rollback_uses_reexported_lookup(tmp_path):
    db_path = str(tmp_path / "qb.db")
    store.init_db(db_path)
    user_id, dataset_id, ack_id, now = _seed_provisional_ack(db_path)
    ok, error = ack_provisional.rollback_backfill_acknowledgement(
        db_path, ack_id, dataset_id, user_id, now=now
    )
    assert (ok, error) == (True, None)
    row = _ack_row(db_path, ack_id)
    assert row["ceiling"] is None
    assert row["backfill_provisional_until"] is None
    assert row["backfill_declined_at"] == now.isoformat()
