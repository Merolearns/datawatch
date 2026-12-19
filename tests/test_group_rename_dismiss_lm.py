"""Track LM pins: rename dismissals extracted, re-exported identically."""

import subprocess
import sys

import group_rename
import group_rename_dismiss
import group_rename_review
import store


def test_dismiss_reexported_identically():
    leaf = group_rename_dismiss.dismiss_group_rename
    assert group_rename_review.dismiss_group_rename is leaf
    assert group_rename.dismiss_group_rename is leaf
    assert store.dismiss_group_rename is leaf
    # Shared helper objects are the same objects in both modules.
    assert group_rename_dismiss._connect is group_rename_review._connect
    assert group_rename_dismiss._audit is group_rename_review._audit
    assert group_rename_dismiss._owned_dataset is (
        group_rename_review._owned_dataset)
    assert group_rename_dismiss._utc_now is group_rename_review._utc_now


def test_leaf_imports_without_review_group_rename_or_store():
    code = (
        "import group_rename_dismiss, sys;"
        "assert 'group_rename_review' not in sys.modules;"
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
    uid = store.create_user(db, "lm-owner", "x")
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


def test_dismiss_round_trip(tmp_path, monkeypatch):
    db, uid, did, contract = _seed(tmp_path, monkeypatch)
    suggestions = store.group_rename_suggestions(db, did, contract)
    assert suggestions
    s = suggestions[0]
    ok, error = group_rename_dismiss.dismiss_group_rename(
        db, did, uid, list_name=s["list_name"],
        rule_index=s["rule_index"], expected=s["expected"],
        arrived=s["arrived"])
    assert (ok, error) == (True, None)
    # The dismissed pair no longer appears in the suggestions.
    remaining = store.group_rename_suggestions(db, did, contract)
    assert all(
        r["expected"] != s["expected"] or r["arrived"] != s["arrived"]
        for r in remaining)
    # Dismissing twice is a quiet success.
    ok, error = group_rename_dismiss.dismiss_group_rename(
        db, did, uid, list_name=s["list_name"],
        rule_index=s["rule_index"], expected=s["expected"],
        arrived=s["arrived"])
    assert (ok, error) == (True, None)


def test_dismiss_guards_refuse_bad_input(tmp_path, monkeypatch):
    db, uid, did, _contract = _seed(tmp_path, monkeypatch)
    ok, error = group_rename_dismiss.dismiss_group_rename(
        db, did, uid + 999, list_name="Locations", rule_index=-1,
        expected="North", arrived="Northh")
    assert ok is None and error == "Dataset not found."
    ok, error = group_rename_dismiss.dismiss_group_rename(
        db, did, uid, list_name="Locations", rule_index=-1,
        expected="North", arrived="East")
    assert ok is None and "no longer suggested" in error
