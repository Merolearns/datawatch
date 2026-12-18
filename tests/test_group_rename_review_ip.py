"""Track IP pins: rename review extracted, re-exported identically."""

import subprocess
import sys

import group_rename
import group_rename_review
import store

REVIEW_NAMES = [
    "MAX_RENAME_TRANSITION_DELIVERIES",
    "MAX_RENAME_TRANSITION_DAYS",
    "accept_group_rename",
    "dismiss_group_rename",
]


def test_review_names_reexported_identically():
    for name in REVIEW_NAMES:
        assert getattr(group_rename, name) is getattr(
            group_rename_review, name), name
        assert getattr(store, name) is getattr(
            group_rename_review, name), name
    assert group_rename_review.MAX_RENAME_TRANSITION_DELIVERIES == 100
    assert group_rename_review.MAX_RENAME_TRANSITION_DAYS == 365


def test_leaf_imports_without_group_rename_or_store():
    code = (
        "import group_rename_review, sys;"
        "assert 'group_rename' not in sys.modules;"
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def _seed(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    import monitor

    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "ip-owner", "x")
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
    return db, uid, did, contract


def test_accept_and_dismiss_round_trip(tmp_path, monkeypatch):
    db, uid, did, contract = _seed(tmp_path, monkeypatch)
    suggestions = store.group_rename_suggestions(db, did, contract)
    assert suggestions
    s = suggestions[0]
    ok, error = group_rename_review.dismiss_group_rename(
        db, did, uid, list_name=s["list_name"],
        rule_index=s["rule_index"], expected=s["expected"],
        arrived=s["arrived"])
    assert (ok, error) == (True, None)
    # Dismissing twice is a quiet success.
    ok, error = group_rename_review.dismiss_group_rename(
        db, did, uid, list_name=s["list_name"],
        rule_index=s["rule_index"], expected=s["expected"],
        arrived=s["arrived"])
    assert (ok, error) == (True, None)
    version, error = group_rename_review.accept_group_rename(
        db, did, uid, list_name=s["list_name"],
        rule_index=s["rule_index"], expected=s["expected"],
        arrived=s["arrived"])
    assert error is None and version == 2
    updated = store.get_dataset(db, did)
    values = updated["contract"]["expected_lists"]["Locations"]
    assert s["arrived"] in values
    assert s["expected"] not in values


def test_review_guards_refuse_bad_input(tmp_path, monkeypatch):
    db, uid, did, _contract = _seed(tmp_path, monkeypatch)
    version, error = group_rename_review.accept_group_rename(
        db, did, uid, list_name="Locations", rule_index=-1,
        expected="North", arrived="Northh",
        transition_deliveries=2, transition_days=2)
    assert version is None and "not both" in error
    version, error = group_rename_review.accept_group_rename(
        db, did, uid, list_name="Locations", rule_index=-1,
        expected="North", arrived="Northh", transition_days=366)
    assert version is None and "1 to 365 days" in error
    ok, error = group_rename_review.dismiss_group_rename(
        db, did, uid + 999, list_name="Locations", rule_index=-1,
        expected="North", arrived="Northh")
    assert ok is None and error == "Dataset not found."
