"""Track EN store split pins: group rename extracted, re-exported."""

import group_rename
import store

RENAME_NAMES = [
    "MAX_RENAME_TRANSITION_DELIVERIES",
    "MAX_RENAME_TRANSITION_DAYS",
    "_init_group_rename_lifecycle",
    "_latest_run_source",
    "_latest_run_row",
    "dry_run_latest",
    "_contract_headers",
    "latest_group_values",
    "group_rename_suggestions",
    "accept_group_rename",
    "dismiss_group_rename",
    "list_group_rename_transitions",
    "active_group_aliases",
    "_complete_group_rename_transition",
    "record_group_rename_delivery",
    "expire_group_rename_transitions",
]


def test_rename_names_reexported_identically():
    for name in RENAME_NAMES:
        assert getattr(store, name) is getattr(group_rename, name), name


def test_rename_constants_reexported():
    assert store.MAX_RENAME_TRANSITION_DELIVERIES == 100
    assert store.MAX_RENAME_TRANSITION_DAYS == 365


def test_rename_round_trip_through_store(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    import monitor

    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "en-owner", "x")
    col = {"name": "location", "type": "string", "required": False,
           "unique": False, "min": None, "max": None,
           "pattern": None, "allowed": None}
    contract = {
        "name": "stock",
        "columns": [col],
        "expected_lists": {"Locations": ["North", "South"]},
        "cross_rules": [
            {"kind": "group_count_band", "group_by": "location",
             "min_rows": 1, "max_rows": 10,
             "expected_list": "Locations"},
        ],
    }
    did = store.create_dataset(db, uid, "sales", contract)
    monitor.execute_run(
        db, store.get_dataset(db, did), "location\nNorthh\nSouth\n",
        "stock.csv", source="manual")
    suggestions = store.group_rename_suggestions(db, did, contract)
    assert suggestions
    assert store.list_group_rename_transitions(db, did) == []
    assert store.active_group_aliases(db, did) == []
    assert store.expire_group_rename_transitions(db) == []
