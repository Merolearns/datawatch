"""Track HQ pins: rename suggestions extracted, re-exported."""

import subprocess
import sys

import group_rename
import group_rename_suggestions as leaf
import store

NAMES = [
    "_latest_run_source",
    "_contract_headers",
    "group_rename_suggestions",
]


def test_suggestion_names_reexported_identically():
    for name in NAMES:
        assert getattr(leaf, name) is getattr(group_rename, name), name
        assert getattr(store, name) is getattr(leaf, name), name


def test_leaf_imports_without_group_rename_or_store():
    code = (
        "import sys; import group_rename_suggestions; "
        "assert 'group_rename' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True,
    )


def _contract():
    col = {"name": "location", "type": "string", "required": False,
           "unique": False, "min": None, "max": None,
           "pattern": None, "allowed": None}
    return {
        "name": "stock",
        "columns": [col],
        "expected_lists": {"Locations": ["North", "South"]},
        "cross_rules": [
            {"kind": "group_count_band", "group_by": "location",
             "min_rows": 1, "max_rows": 10,
             "expected_list": "Locations"},
        ],
    }


def test_suggestions_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    import monitor

    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "hq-owner", "x")
    contract = _contract()
    did = store.create_dataset(db, uid, "sales", contract)
    assert leaf.group_rename_suggestions(db, did, contract) == []
    monitor.execute_run(
        db, store.get_dataset(db, did),
        "location\nNorthh\nSouth\n", "stock.csv", source="manual")
    suggestions = leaf.group_rename_suggestions(db, did, contract)
    assert len(suggestions) == 1
    assert suggestions[0]["expected"] == "North"
    assert suggestions[0]["arrived"] == "Northh"
    assert suggestions[0]["list_name"] == "Locations"
    assert suggestions[0]["rule_count"] == 1


def test_helpers_round_trip(tmp_path):
    contract = _contract()
    rows = [{"location": "North"}]
    assert leaf._contract_headers(contract, rows) == {
        "location": "location"}
    assert leaf._contract_headers(contract, []) == {"location": None}
    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "hq-helper", "x")
    did = store.create_dataset(db, uid, "sales", contract)
    import dbconn

    with dbconn.connect(db) as conn:
        assert leaf._latest_run_source(conn, did) == (None, None, None)
