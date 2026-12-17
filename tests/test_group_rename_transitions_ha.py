"""Track HA pins: rename transition lifecycle extracted, re-exported."""

import subprocess
import sys

import dbconn
import group_rename
import group_rename_transitions
import store

TRANSITION_NAMES = [
    "list_group_rename_transitions",
    "active_group_aliases",
    "record_group_rename_delivery",
    "expire_group_rename_transitions",
    "_complete_group_rename_transition",
]


def test_transition_names_reexported_identically():
    for name in TRANSITION_NAMES:
        leaf = getattr(group_rename_transitions, name)
        assert getattr(group_rename, name) is leaf, name
        assert getattr(store, name) is leaf, name


def test_leaf_imports_without_group_rename_or_store():
    code = (
        "import sys\n"
        "import group_rename_transitions\n"
        "assert 'group_rename' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def _seed(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "ha-owner", "x")
    contract = {
        "name": "stock",
        "columns": [
            {"name": "location", "type": "string", "required": False,
             "unique": False, "min": None, "max": None,
             "pattern": None, "allowed": None}
        ],
        "expected_lists": {"Locations": ["North", "South"]},
        "cross_rules": [
            {"kind": "group_count_band", "group_by": "location",
             "min_rows": 1, "max_rows": 10,
             "expected_list": "Locations"},
        ],
    }
    did = store.create_dataset(db, uid, "sales", contract)
    return db, uid, did


def _insert_transition(db, did, uid, **overrides):
    row = {
        "dataset_id": did,
        "list_name": "Locations",
        "rule_index": -1,
        "group_by": "location",
        "old_value": "North",
        "new_value": "Northh",
        "remaining_deliveries": 2,
        "expires_at": None,
        "contract_version_id": None,
        "created_by_user_id": uid,
        "created_at": "2026-12-17T00:00:00+00:00",
    }
    row.update(overrides)
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with dbconn.connect(db) as conn:
        return conn.execute(
            f"INSERT INTO group_rename_transitions ({columns})"
            f" VALUES ({marks})",
            tuple(row.values()),
        ).lastrowid


def test_list_aliases_and_delivery_countdown_round_trip(tmp_path):
    db, uid, did = _seed(tmp_path)
    _insert_transition(db, did, uid)
    listed = store.list_group_rename_transitions(db, did)
    assert len(listed) == 1
    assert listed[0]["old_value"] == "North"
    assert listed[0]["remaining_deliveries"] == 2
    assert store.active_group_aliases(db, did) == [
        {"list_name": "Locations", "rule_index": -1,
         "group_by": "location", "old": "North", "new": "Northh"}
    ]
    assert store.record_group_rename_delivery(db, did) == []
    listed = store.list_group_rename_transitions(db, did)
    assert listed[0]["remaining_deliveries"] == 1


def test_expire_completes_transition_round_trip(tmp_path):
    db, uid, did = _seed(tmp_path)
    _insert_transition(
        db, did, uid, remaining_deliveries=None,
        expires_at="2020-01-01T00:00:00+00:00")
    completed = store.expire_group_rename_transitions(db)
    assert len(completed) == 1
    assert completed[0]["dataset_id"] == did
    assert completed[0]["reason"] == "days"
    assert store.list_group_rename_transitions(db, did) == []
    assert store.expire_group_rename_transitions(db) == []
    assert store.record_group_rename_delivery(db, did) == []
