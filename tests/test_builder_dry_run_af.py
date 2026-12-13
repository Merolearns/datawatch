"""Track AF: builder dry-run, list promotion, rename lifecycle.

The contract builder can dry run an edited contract against the
latest delivery without saving anything, promote typed expected
groups to a shared named list, and fill a named list from the
last delivery. Rename suggestions can be dismissed until the
contract changes, or accepted as a both-names transition that
drops the old name automatically after a chosen span.
"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import engine
import monitor
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "dryrun.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "dry-user", "password": "password123"},
    )
    return client


def col(name, col_type="string", **kw):
    base = {
        "name": name,
        "type": col_type,
        "required": False,
        "unique": False,
        "min": None,
        "max": None,
        "pattern": None,
        "allowed": None,
    }
    base.update(kw)
    return base


STOCK = {
    "name": "stock",
    "columns": [
        col("location"),
        col("sku"),
        col("qty", "number"),
        col("status", allowed=["paid", "open", "void"]),
    ],
    "expected_lists": {"Locations": ["North", "South"]},
}
COUNT_RULE = {
    "kind": "group_count_band",
    "group_by": "location",
    "min_rows": 1,
    "max_rows": 10,
    "expected_list": "Locations",
}


def contract(*rules, **kw):
    base = dict(STOCK, cross_rules=list(rules) or [COUNT_RULE])
    base.update(kw)
    return base


BUILDER_FORM = {
    "dataset_name": "stock",
    "col_name": ["location", "sku", "qty", "status"],
    "col_type": ["string", "string", "number", "string"],
    "col_required": ["no"] * 4,
    "col_unique": ["no"] * 4,
    "col_min": [""] * 4,
    "col_max": [""] * 4,
    "col_pattern": [""] * 4,
    "col_allowed": ["", "", "", "paid, open, void"],
    "col_aliases": [""] * 4,
    "col_severity": ["error"] * 4,
    "col_date_format": [""] * 4,
    "list_name": ["Locations", ""],
    "list_values": ["North\nSouth", ""],
    "rule_kind": ["group_count_band", ""],
    "rule_left": ["location", "location"],
    "rule_op": ["lte", "lte"],
    "rule_right": ["location", "location"],
    "rule_result": ["", ""],
    "rule_tolerance": ["", ""],
    "rule_relative_tolerance": ["", ""],
    "rule_when_value": ["", ""],
    "rule_expected": ["", ""],
    "rule_min": ["1", ""],
    "rule_max": ["10", ""],
    "rule_severity": ["error", "error"],
    "rule_filter_column": ["", ""],
    "rule_filter_values": ["", ""],
    "rule_expected_groups": ["", ""],
    "rule_expected_list": ["Locations", ""],
    "rule_strict_groups": ["", ""],
}

GOOD = (
    "location,sku,qty,status\n"
    "North,A1,1,paid\nSouth,B1,1,paid\n"
)
RENAMED = (
    "location,sku,qty,status\n"
    "Nroth,A1,1,paid\nSouth,B1,1,paid\n"
)


def make_dataset(db, contract_obj=None):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "stock", contract_obj or contract()
    )
    return user_id, store.get_dataset(db, dataset_id)


def saved_dataset(authed, db):
    user = store.get_user(db, "dry-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    return user, store.get_dataset(db, dataset["id"])


# ---- dry run ---------------------------------------------------------------


def test_dry_run_preview_is_pure(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user, dataset = saved_dataset(authed, db)
    monitor.execute_run(db, dataset, GOOD, "stock.csv")
    before = (
        len(store.list_contract_versions(db, dataset["id"], user["id"])),
        len(store.list_runs(db, dataset["id"])),
        len(store.list_alerts(db, user["id"])),
        len(store.list_audit_log(db, dataset_id=dataset["id"])),
    )
    form = dict(
        BUILDER_FORM,
        action="dry_run",
        list_values=["North\nSouth\nEast", ""],
    )
    resp = authed.post(f"/datasets/{dataset['id']}/edit", data=form)
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "Dry run preview" in page
    assert "Nothing was saved" in page
    assert "East" in page
    # Edited contract flags the missing East group; actual was clean.
    assert "group_count_band" in page
    after = (
        len(store.list_contract_versions(db, dataset["id"], user["id"])),
        len(store.list_runs(db, dataset["id"])),
        len(store.list_alerts(db, user["id"])),
        len(store.list_audit_log(db, dataset_id=dataset["id"])),
    )
    assert after == before
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["expected_lists"] == {"Locations": ["North", "South"]}


def test_dry_run_no_run_and_source_missing(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    _user, dataset = saved_dataset(authed, db)
    form = dict(BUILDER_FORM, action="dry_run")
    page = authed.post(
        f"/datasets/{dataset['id']}/edit", data=form
    ).get_data(as_text=True)
    assert "No delivery has run yet" in page
    monitor.execute_run(db, dataset, GOOD, "stock.csv")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE runs SET source_csv_text = NULL")
    page = authed.post(
        f"/datasets/{dataset['id']}/edit", data=form
    ).get_data(as_text=True)
    assert "kept no source file" in page
    assert "purged" in page


def test_dry_run_store_states(db):
    _user_id, dataset = make_dataset(db)
    assert store.dry_run_latest(
        db, dataset["id"], contract()
    )["state"] == "no_run"
    monitor.execute_run(db, dataset, GOOD, "stock.csv")
    result = store.dry_run_latest(db, dataset["id"], contract())
    assert result["state"] == "ok"
    assert result["actual"]["errors"] == 0
    assert result["preview"]["errors"] == 0
    assert result["preview"]["score"] == 100.0


# ---- promote and fill -------------------------------------------------------


def test_builder_offers_promote_and_list_fill(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    _user, dataset = saved_dataset(authed, db)
    monitor.execute_run(db, dataset, GOOD, "stock.csv")
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert "Promote to named list" in page
    assert "promote-groups" in page
    assert "now share it" in page
    assert "Fill list from last delivery" in page
    assert "list-fill-column" in page
    assert "Dry run against last delivery" in page


def test_promoted_form_round_trip(authed, db):
    # The form the promote button produces: values in the list
    # editor, both rules pointing at the named list.
    form = dict(
        BUILDER_FORM,
        rule_kind=["group_count_band", "group_unique", ""],
        rule_left=["location", "sku", "location"],
        rule_right=["location", "location", "location"],
        rule_op=["lte"] * 3,
        rule_result=[""] * 3,
        rule_tolerance=[""] * 3,
        rule_relative_tolerance=[""] * 3,
        rule_when_value=[""] * 3,
        rule_expected=[""] * 3,
        rule_min=["1", "", ""],
        rule_max=["10", "", ""],
        rule_severity=["error"] * 3,
        rule_filter_column=[""] * 3,
        rule_filter_values=[""] * 3,
        rule_expected_groups=[""] * 3,
        rule_expected_list=["Locations", "Locations", ""],
        rule_strict_groups=[""] * 3,
    )
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 302
    _user, dataset = saved_dataset(authed, db)
    saved = dataset["contract"]
    assert saved["expected_lists"] == {"Locations": ["North", "South"]}
    assert [r["expected_list"] for r in saved["cross_rules"]] == [
        "Locations", "Locations",
    ]


# ---- dismiss ----------------------------------------------------------------


def test_dismiss_hides_until_contract_changes(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    suggestions = store.group_rename_suggestions(
        db, dataset["id"], dataset["contract"]
    )
    assert len(suggestions) == 1
    ok, error = store.dismiss_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        contract_version_id=dataset["current_contract_version_id"],
    )
    assert ok and error is None
    assert store.group_rename_suggestions(
        db, dataset["id"], dataset["contract"]
    ) == []
    audit = store.list_audit_log(
        db, dataset_id=dataset["id"],
        event_type="expected_group_rename_dismissed",
    )
    assert len(audit) == 1
    assert "Nroth" not in json.dumps(audit[0]["metadata"])
    # A contract change creates a new version; the suggestion
    # returns because the dismissal was bound to the old one.
    changed = contract(dict(COUNT_RULE, max_rows=11))
    store.update_dataset_contract(
        db, dataset["id"], user_id, "stock", changed
    )
    refreshed = store.get_dataset(db, dataset["id"])
    suggestions = store.group_rename_suggestions(
        db, dataset["id"], refreshed["contract"]
    )
    assert len(suggestions) == 1
    assert suggestions[0]["expected"] == "North"


def test_dismiss_guards(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    _ok, error = store.dismiss_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="South", arrived="Suth", run_id=run_id,
    )
    assert "no longer suggested" in error
    other = store.create_user(db, "other", "hash")
    _ok, error = store.dismiss_group_rename(
        db, dataset["id"], other,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
    )
    assert error == "Dataset not found."


# ---- accept both ------------------------------------------------------------


def test_engine_alias_either_name_satisfies():
    rows = [
        {"location": "Nroth", "sku": "A1", "qty": "1",
         "status": "paid"},
        {"location": "South", "sku": "B1", "qty": "1",
         "status": "paid"},
    ]
    both = contract(
        expected_lists={"Locations": ["North", "South", "Nroth"]}
    )
    alias = [{
        "list_name": "Locations", "rule_index": -1,
        "group_by": "location", "old": "North", "new": "Nroth",
    }]
    assert engine.validate(rows, both)["passed"] is False
    assert engine.validate(
        rows, both, group_aliases=alias
    )["passed"] is True
    neither = [dict(rows[1])]
    result = engine.validate(neither, both, group_aliases=alias)
    assert result["passed"] is False
    messages = [v["message"] for v in result["violations"]]
    assert any(
        "'North' or 'Nroth' is expected" in m for m in messages
    )


def test_accept_both_deliveries_then_old_drops(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    version, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_deliveries=2,
    )
    assert error is None and version == 2
    saved = store.get_dataset(db, dataset["id"])
    assert saved["contract"]["expected_lists"] == {
        "Locations": ["North", "South", "Nroth"]
    }
    transitions = store.list_group_rename_transitions(db, dataset["id"])
    assert len(transitions) == 1
    assert transitions[0]["remaining_deliveries"] == 2
    # Either name satisfies presence while the transition runs.
    _id, result = monitor.execute_run(db, saved, RENAMED, "s.csv")
    assert result["passed"] is True
    saved = store.get_dataset(db, dataset["id"])
    _id, result = monitor.execute_run(db, saved, GOOD, "s.csv")
    assert result["passed"] is True
    # Second delivery spent the transition: old name dropped.
    saved = store.get_dataset(db, dataset["id"])
    assert saved["contract"]["expected_lists"] == {
        "Locations": ["South", "Nroth"]
    }
    assert store.list_group_rename_transitions(db, dataset["id"]) == []
    alerts = store.list_alerts(db, user_id)
    assert any(
        a["rule"] == "group_rename_transition_completed"
        for a in alerts
    )
    audit = store.list_audit_log(
        db, dataset_id=dataset["id"],
        event_type="expected_group_rename_transition_completed",
    )
    assert len(audit) == 1
    assert audit[0]["metadata"]["dropped"] is True
    assert "North" not in json.dumps(audit[0]["metadata"])


def test_accept_both_days_expiry(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    version, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_days=7,
    )
    assert error is None and version == 2
    soon = datetime.now(timezone.utc) + timedelta(days=3)
    assert monitor.evaluate_group_rename_transitions(db, now=soon) == []
    assert len(store.list_group_rename_transitions(db, dataset["id"])) == 1
    later = datetime.now(timezone.utc) + timedelta(days=8)
    created = monitor.evaluate_group_rename_transitions(db, now=later)
    assert len(created) == 1
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["expected_lists"] == {"Locations": ["South", "Nroth"]}
    # Repeat ticks never re-alert or re-drop.
    assert monitor.evaluate_group_rename_transitions(db, now=later) == []


def test_accept_both_guards(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    _v, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_deliveries=2, transition_days=7,
    )
    assert "not both" in error
    _v, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_deliveries=0,
    )
    assert "1 to" in error
    _v, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_days=9999,
    )
    assert "1 to" in error


def test_rename_route_dismiss_and_accept_both(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    _user, dataset = saved_dataset(authed, db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    page = authed.get(f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert "Accept both" in page
    assert "Dismiss suggestion" in page
    resp = authed.post(
        f"/datasets/{dataset['id']}/group-renames",
        data={
            "action": "accept_both",
            "transition_amount": "3",
            "transition_unit": "deliveries",
            "list_name": "Locations",
            "rule_index": "0",
            "expected": "North",
            "arrived": "Nroth",
            "run_id": str(run_id),
        },
    )
    assert resp.status_code == 302
    page = authed.get(f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert "Group rename transitions" in page
    assert "Old name drops after 3 more deliveries" in page


def test_transition_round_trips_and_clone_is_clean(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user, dataset = saved_dataset(authed, db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    store.accept_group_rename(
        db, dataset["id"], user["id"],
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_days=30,
    )
    exported = authed.get(
        f"/datasets/{dataset['id']}/contract.json"
    ).get_data(as_text=True)
    payload = json.loads(exported)
    assert payload["contract"]["expected_lists"] == {
        "Locations": ["North", "South", "Nroth"]
    }
    resp = authed.post(
        "/datasets/import-contract", data={"contract_json": exported}
    )
    assert resp.status_code == 302
    clone_id = store.clone_dataset(db, dataset["id"], user["id"])
    cloned = store.get_dataset(db, clone_id)["contract"]
    assert cloned["expected_lists"] == {
        "Locations": ["North", "South", "Nroth"]
    }
    # Lifecycle state does not clone: no transition, no dismissal.
    assert store.list_group_rename_transitions(db, clone_id) == []
    assert store.active_group_aliases(db, clone_id) == []
