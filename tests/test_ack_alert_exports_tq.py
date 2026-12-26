"""Track TQ pins: the ack alert binding group lives in
ack_alert_exports.py; acks binds the six names from the leaf,
the leaf binds the identical objects from ack_alerts, and
store keeps resolving them through acks.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import ack_alert_exports
import ack_alerts
import acks
import store

NAMES = (
    "_ACK_ALERT_MARKERS",
    "acknowledgement_alert_candidates",
    "mark_acknowledgement_alerted",
    "guard_notice_pending",
    "dismiss_guard_notice",
    "set_acknowledgement_materiality",
)

FUNCTIONS = NAMES[1:]


def test_leaf_binds_canonical_objects():
    for name in NAMES:
        assert getattr(ack_alert_exports, name) is getattr(ack_alerts, name)


def test_acks_binds_leaf_objects():
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_alert_exports, name)


def test_store_binds_acks_objects():
    for name in NAMES:
        assert getattr(store, name) is getattr(acks, name)


def test_identity_chain_all_hops():
    for name in NAMES:
        assert (
            getattr(ack_alerts, name)
            is getattr(ack_alert_exports, name)
            is getattr(acks, name)
            is getattr(store, name)
        )


def test_module_homes_stay_canonical():
    for name in FUNCTIONS:
        assert getattr(ack_alert_exports, name).__module__ == "ack_alerts"
        assert getattr(acks, name).__module__ == "ack_alerts"


def test_markers_dict_exact_and_shared():
    expected = {
        "expiring": "expiry_alerted_at",
        "expired": "expired_alerted_at",
        "reactivated": "reactivated_alerted_at",
    }
    assert ack_alert_exports._ACK_ALERT_MARKERS == expected
    assert ack_alert_exports._ACK_ALERT_MARKERS is ack_alerts._ACK_ALERT_MARKERS
    assert acks._ACK_ALERT_MARKERS is ack_alerts._ACK_ALERT_MARKERS
    assert store._ACK_ALERT_MARKERS is ack_alerts._ACK_ALERT_MARKERS


def test_leaf_imports_only_canonical():
    code = (
        "import sys\n"
        "import ack_alert_exports\n"
        "assert 'ack_alerts' in sys.modules\n"
        "assert 'acks' not in sys.modules, 'acks leaked'\n"
        "assert 'store' not in sys.modules, 'store leaked'\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path_protocol2():
    for name in FUNCTIONS:
        blob = pickle.dumps(getattr(ack_alert_exports, name), protocol=2)
        assert pickle.loads(blob) is getattr(ack_alerts, name)


def test_pickle_by_canonical_and_facade_paths():
    for name in FUNCTIONS:
        for module in (ack_alerts, acks, store):
            blob = pickle.dumps(getattr(module, name), protocol=2)
            assert pickle.loads(blob) is getattr(ack_alerts, name)


def _fresh_db(tmp_path):
    import store_init

    db_path = str(tmp_path / "tq.db")
    store_init.init_db(db_path)
    return db_path


def test_guard_notice_round_trip_through_store(tmp_path):
    import dbconn

    db_path = _fresh_db(tmp_path)
    user_id = store.create_user(db_path, "tq_guard_user", "hash")
    with dbconn.connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET guard_notice_pending = 1 WHERE id = ?",
            (user_id,),
        )
    assert store.guard_notice_pending(db_path, user_id) is True
    assert store.dismiss_guard_notice(db_path, user_id) is True
    assert store.guard_notice_pending(db_path, user_id) is False
    assert store.dismiss_guard_notice(db_path, user_id) is False


def test_candidates_empty_on_fresh_db(tmp_path):
    db_path = _fresh_db(tmp_path)
    assert store.acknowledgement_alert_candidates(db_path) == []


def test_materiality_refusals_through_store(tmp_path):
    db_path = _fresh_db(tmp_path)
    user_id = store.create_user(db_path, "tq_mat_user", "hash")
    ok, error = store.set_acknowledgement_materiality(
        db_path, 1, 999, user_id, "0"
    )
    assert ok is False
    assert error.startswith("The materiality percentage must be a number")
    ok, error = store.set_acknowledgement_materiality(
        db_path, 1, 999, user_id, "5"
    )
    assert (ok, error) == (False, "Dataset not found.")


def test_patch_leaf_does_not_rebind_facades():
    original = ack_alert_exports.guard_notice_pending
    sentinel = object()
    try:
        ack_alert_exports.guard_notice_pending = sentinel
        assert acks.guard_notice_pending is original
        assert store.guard_notice_pending is original
    finally:
        ack_alert_exports.guard_notice_pending = original


def test_patch_acks_does_not_rebind_store_or_leaf():
    original = acks.dismiss_guard_notice
    sentinel = object()
    try:
        acks.dismiss_guard_notice = sentinel
        assert store.dismiss_guard_notice is original
        assert ack_alert_exports.dismiss_guard_notice is original
    finally:
        acks.dismiss_guard_notice = original
