"""Track TC pins: the alerts inbox lives in alerts_inbox.py.

create_alert, list_alerts, unread_alert_count, and
acknowledge_alert moved verbatim out of schedules_alerts.py.
schedules_alerts re-exports them, datasets and store re-export
them onward, and the leaf resolves the connection factory and the
clock through the schedules_alerts module object at call time so
the schedules_alerts patch seams govern exactly as before.
"""

import pickle
import subprocess
import sys

import alerts_inbox
import datasets
import events
import schedules_alerts
import store
from acks import _is_sample_contract_json

MOVED = ("create_alert", "list_alerts", "unread_alert_count", "acknowledge_alert")


def _seed(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    other_id = store.create_user(db, "other", "hash")
    dataset_id = store.create_dataset(db, user_id, "Client A", {"columns": []})
    return db, user_id, other_id, dataset_id


def test_reexport_identity_at_every_hop():
    for name in MOVED:
        leaf = getattr(alerts_inbox, name)
        assert getattr(schedules_alerts, name) is leaf
        assert getattr(datasets, name) is leaf
        assert getattr(store, name) is leaf


def test_module_home_is_the_leaf():
    for name in MOVED:
        assert getattr(alerts_inbox, name).__module__ == "alerts_inbox"


def test_collaborator_identity():
    assert alerts_inbox.events is events
    assert alerts_inbox._is_sample_contract_json is _is_sample_contract_json
    assert alerts_inbox.sqlite3 is sys.modules["sqlite3"]


def test_leaf_import_loads_no_facades():
    code = (
        "import sys; import alerts_inbox; "
        "print('datasets' in sys.modules, 'store' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False False"


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(alerts_inbox, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_create_and_dedupe_round_trip(tmp_path):
    db, user_id, _other, dataset_id = _seed(tmp_path)
    first = alerts_inbox.create_alert(
        db, dataset_id, 11, "score", "Score dropped", dedupe_key="k1"
    )
    assert first is not None
    again = alerts_inbox.create_alert(
        db, dataset_id, 12, "score", "Score dropped", dedupe_key="k1"
    )
    assert again is None
    plain = alerts_inbox.create_alert(db, dataset_id, 13, "freshness", "Late")
    assert plain is not None and plain != first


def test_list_alerts_scoped_to_owner(tmp_path):
    db, user_id, other_id, dataset_id = _seed(tmp_path)
    alerts_inbox.create_alert(db, dataset_id, 11, "score", "Score dropped")
    rows = alerts_inbox.list_alerts(db, user_id)
    assert len(rows) == 1
    assert rows[0]["dataset_name"] == "Client A"
    assert rows[0]["acknowledged"] is False
    assert alerts_inbox.list_alerts(db, other_id) == []


def test_unread_count_and_acknowledge_round_trip(tmp_path):
    db, user_id, other_id, dataset_id = _seed(tmp_path)
    alert_id = alerts_inbox.create_alert(db, dataset_id, 11, "score", "Low")
    alerts_inbox.create_alert(db, dataset_id, 12, "score", "Low again")
    assert alerts_inbox.unread_alert_count(db, user_id) == 2
    assert alerts_inbox.acknowledge_alert(db, alert_id, other_id) is False
    assert alerts_inbox.unread_alert_count(db, user_id) == 2
    assert alerts_inbox.acknowledge_alert(db, alert_id, user_id) is True
    assert alerts_inbox.unread_alert_count(db, user_id) == 1


def test_resident_clock_patch_governs_leaf(tmp_path):
    db, user_id, _other, dataset_id = _seed(tmp_path)
    original = schedules_alerts._utc_now
    schedules_alerts._utc_now = lambda: "2030-01-02T03:04:05"
    try:
        alert_id = alerts_inbox.create_alert(db, dataset_id, 11, "score", "Low")
    finally:
        schedules_alerts._utc_now = original
    row = [r for r in alerts_inbox.list_alerts(db, user_id) if r["id"] == alert_id]
    assert row and row[0]["created_at"] == "2030-01-02T03:04:05"


def test_resident_connect_patch_governs_leaf(tmp_path):
    db, user_id, _other, dataset_id = _seed(tmp_path)
    calls = []
    original = schedules_alerts._connect

    def counting_connect(db_path):
        calls.append(db_path)
        return original(db_path)

    schedules_alerts._connect = counting_connect
    try:
        alerts_inbox.create_alert(db, dataset_id, 11, "score", "Low")
        alerts_inbox.unread_alert_count(db, user_id)
    finally:
        schedules_alerts._connect = original
    assert calls == [db, db]


def test_leaf_clock_wrapper_reads_resident_attribute():
    original = schedules_alerts._utc_now
    schedules_alerts._utc_now = lambda: "2031-05-06T07:08:09"
    try:
        assert alerts_inbox._utc_now() == "2031-05-06T07:08:09"
    finally:
        schedules_alerts._utc_now = original


def test_schedules_and_rules_stay_resident():
    for name in (
        "upsert_schedule",
        "get_schedule",
        "list_due_schedules",
        "touch_schedule",
        "set_alert_rules",
        "get_alert_rules",
    ):
        assert getattr(schedules_alerts, name).__module__ == "schedules_alerts"
