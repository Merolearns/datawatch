"""Track AD: shared expected lists, populate, rename pairing.

Grouped rules can reference a named expected list on the contract
instead of embedding values, so rules expecting the same groups
cannot drift. The builder can fill typed groups from the last
delivery for review. A missing expected group beside a look-alike
arrival pairs as a likely rename, accepted only by the owner.
"""

import json

import pytest

import checker
import contract_diff
import engine
import monitor
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "shared.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "shared-user", "password": "password123"},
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
UNIQUE_RULE = {
    "kind": "group_unique",
    "column": "sku",
    "group_by": "location",
    "expected_list": "Locations",
}


def contract(*rules, **kw):
    base = dict(STOCK, cross_rules=list(rules))
    base.update(kw)
    return base


def row(location="North", sku="A1", qty="1", status="paid"):
    return {
        "location": location, "sku": sku, "qty": qty,
        "status": status,
    }


# ---- named list references -------------------------------------------------


def test_named_list_judges_like_embedded():
    rows = [row()]
    named = engine.validate(rows, contract(COUNT_RULE))
    embedded = engine.validate(
        rows,
        contract(
            dict(
                COUNT_RULE,
                expected_groups=["North", "South"],
                expected_list=None,
            ),
            expected_lists=None,
        ),
    )
    # The embedded spelling above still carries expected_list=None;
    # build it cleanly for the comparison.
    clean = {k: v for k, v in COUNT_RULE.items() if k != "expected_list"}
    clean["expected_groups"] = ["North", "South"]
    embedded = engine.validate(
        rows, contract(clean, expected_lists=None)
    )
    assert named["passed"] is False
    assert named["cross_errors"] == embedded["cross_errors"] == 1
    assert named["cross_checks_run"] == embedded["cross_checks_run"]
    assert named["violations"][0]["value"] == "South"


def test_two_rules_share_one_list_without_drift():
    result = engine.validate(
        [row()], contract(COUNT_RULE, UNIQUE_RULE)
    )
    missing = [
        v for v in result["violations"] if v["value"] == "South"
    ]
    assert len(missing) == 2
    # Editing the one list changes both rules at once.
    edited = contract(
        COUNT_RULE, UNIQUE_RULE,
        expected_lists={"Locations": ["North"]},
    )
    assert engine.validate([row()], edited)["passed"] is True


def test_dangling_reference_rejected_plainly():
    bad = contract(dict(COUNT_RULE, expected_list="Depots"))
    with pytest.raises(ValueError, match="does not exist"):
        engine.validate_contract(bad)
    no_lists = contract(COUNT_RULE, expected_lists=None)
    with pytest.raises(ValueError, match="does not exist"):
        engine.validate_contract(no_lists)


def test_both_sources_rejected():
    bad = contract(
        dict(COUNT_RULE, expected_groups=["North"])
    )
    with pytest.raises(ValueError, match="not both"):
        engine.validate_contract(bad)


def test_strict_with_named_list():
    rule = dict(COUNT_RULE, strict_groups=True)
    rows = [row(), row("South", "B1"), row("East", "C1")]
    result = engine.validate(rows, contract(rule))
    assert result["passed"] is False
    assert any(
        "not in the expected group list" in v["message"]
        for v in result["violations"]
    )


def test_named_list_dead_value_rejected():
    stock = dict(STOCK)
    stock["columns"] = [
        col("location", allowed=["North", "South"]),
        col("sku"), col("qty", "number"),
        col("status", allowed=["paid", "open", "void"]),
    ]
    bad = dict(
        stock,
        cross_rules=[COUNT_RULE],
        expected_lists={"Locations": ["North", "East"]},
    )
    with pytest.raises(ValueError, match="never arrive"):
        engine.validate_contract(bad)


def test_named_list_filter_exclusion_rejected():
    rule = dict(
        COUNT_RULE,
        filter_column="location",
        filter_values=["North"],
    )
    with pytest.raises(ValueError, match="excluded by"):
        engine.validate_contract(contract(rule))


def test_list_shape_validation():
    for lists, match in [
        ({"Locations": []}, "must hold"),
        ({"Locations": ["North", "North"]}, "must hold"),
        ({"Locations": [" North"]}, "must hold"),
        ({" Locations": ["North"]}, "list names"),
        ({"": ["North"]}, "list names"),
        (["North"], "up to"),
        (
            {f"L{i}": ["North"] for i in range(21)},
            "up to",
        ),
    ]:
        with pytest.raises(ValueError, match=match):
            engine.validate_contract(
                contract(COUNT_RULE, expected_lists=lists)
            )


def test_unused_list_allowed_but_checked():
    ok = contract(
        dict(COUNT_RULE, expected_list=None,
             expected_groups=["North"]),
        expected_lists={"Staged": ["East"]},
    )
    ok["cross_rules"] = [
        {k: v for k, v in ok["cross_rules"][0].items()
         if k != "expected_list"}
    ]
    engine.validate_contract(ok)
    bad = dict(ok, expected_lists={"Staged": []})
    with pytest.raises(ValueError, match="must hold"):
        engine.validate_contract(bad)


def test_describe_named_list():
    text = engine.describe_cross_rule(COUNT_RULE, contract(COUNT_RULE))
    assert "'Locations' list (2 groups)" in text
    bare = engine.describe_cross_rule(COUNT_RULE)
    assert "'Locations' list" in bare


def test_diff_shows_list_changes_by_value():
    before = contract(COUNT_RULE)
    after = contract(
        COUNT_RULE,
        expected_lists={"Locations": ["North", "East"]},
    )
    diff = contract_diff.contract_diff(before, after)
    assert diff["expected_lists_changed"] == [
        "Expected list 'Locations' changed: added East; removed South"
    ]
    added = contract_diff.contract_diff(
        contract(COUNT_RULE, expected_lists=None), before
    )
    assert added["expected_lists_changed"] == [
        "Expected list 'Locations' added: North, South"
    ]
    removed = contract_diff.contract_diff(before, contract(
        COUNT_RULE, expected_lists=None))
    assert "removed: North, South" in (
        removed["expected_lists_changed"][0]
    )
    same = contract_diff.contract_diff(before, contract(COUNT_RULE))
    assert same["expected_lists_changed"] == []


# ---- sanitize, export, import, clone ---------------------------------------


def test_sanitize_keeps_lists_and_references():
    raw = contract(COUNT_RULE)
    cleaned = checker.sanitize_contract(raw)
    assert cleaned["expected_lists"] == {"Locations": ["North", "South"]}
    assert cleaned["cross_rules"][0]["expected_list"] == "Locations"


def test_sanitize_refuses_dangling_reference():
    # Dropping the rule would silently remove protection the
    # owner believes is saved; refuse the contract instead.
    raw = contract(dict(COUNT_RULE, expected_list="Depots"))
    assert checker.sanitize_contract(raw) is None


def test_sanitize_refuses_broken_list():
    raw = contract(
        COUNT_RULE, expected_lists={"Locations": ["North", "North"]}
    )
    assert checker.sanitize_contract(raw) is None


BUILDER_FORM = {
    "dataset_name": "stock",
    "contract_origin": "manual",
    "template_slug": "",
    "template_variant": "full",
    "example_slug": "",
    "col_name": ["location", "sku", "qty", "status"],
    "col_type": ["string", "string", "number", "string"],
    "col_required": ["no"] * 4,
    "col_unique": ["no"] * 4,
    "col_min": [""] * 4,
    "col_max": [""] * 4,
    "col_pattern": [""] * 4,
    "col_allowed": ["", "", "", "paid, open, void"],
    "col_aliases": [""] * 4,
    "col_date_format": [""] * 4,
    "list_name": ["Locations", ""],
    "list_values": ["North\nSouth", ""],
    "rule_kind": ["group_count_band", "group_unique", ""],
    "rule_left": ["location", "sku", "location"],
    "rule_op": ["lte"] * 3,
    "rule_right": ["location", "location", "location"],
    "rule_result": [""] * 3,
    "rule_tolerance": [""] * 3,
    "rule_relative_tolerance": [""] * 3,
    "rule_when_value": [""] * 3,
    "rule_expected": [""] * 3,
    "rule_min": ["1", "", ""],
    "rule_max": ["10", "", ""],
    "rule_severity": ["error"] * 3,
    "rule_filter_column": ["", "", ""],
    "rule_filter_values": ["", "", ""],
    "rule_expected_groups": ["", "", ""],
    "rule_expected_list": ["Locations", "Locations", ""],
    "rule_strict_groups": ["yes", "", ""],
}


def saved_contract(authed, db):
    user = store.get_user(db, "shared-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    return user, dataset, store.get_dataset(
        db, dataset["id"]
    )["contract"]


def test_builder_round_trip_named_list(authed, db):
    resp = authed.post("/datasets/new", data=BUILDER_FORM)
    assert resp.status_code == 302
    _user, dataset, saved = saved_contract(authed, db)
    assert saved["expected_lists"] == {
        "Locations": ["North", "South"]
    }
    assert [r["expected_list"] for r in saved["cross_rules"]] == [
        "Locations", "Locations",
    ]
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert 'value="Locations"' in page
    assert "North\nSouth</textarea>" in page
    detail = authed.get(
        f"/datasets/{dataset['id']}"
    ).get_data(as_text=True)
    assert "from the &#39;Locations&#39; list (2 groups)" in detail
    assert "Expected group lists" in detail


def test_builder_list_errors_block_plainly(authed, db):
    cases = [
        ({"list_name": ["Locations"], "list_values": [""]},
         "has no groups"),
        ({"list_name": [""], "list_values": ["North"]},
         "no name"),
        (
            {"list_name": ["Locations", "Locations"],
             "list_values": ["North", "South"]},
            "defined twice",
        ),
        (
            {"rule_expected_groups": ["North", "", ""]},
            "not both",
        ),
        (
            {"rule_expected_list": ["Depots", "Locations", ""]},
            "does not exist",
        ),
    ]
    for override, message in cases:
        form = dict(BUILDER_FORM, **override)
        resp = authed.post("/datasets/new", data=form)
        assert resp.status_code == 200, override
        assert message in resp.get_data(as_text=True), override
    user = store.get_user(db, "shared-user")
    assert store.list_datasets(db, user["id"]) == []


def test_export_import_clone_keep_lists(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user, dataset, _saved = saved_contract(authed, db)
    exported = authed.get(
        f"/datasets/{dataset['id']}/contract.json"
    ).get_data(as_text=True)
    payload = json.loads(exported)
    assert payload["contract"]["expected_lists"] == {
        "Locations": ["North", "South"]
    }
    assert payload["contract"]["cross_rules"][0][
        "expected_list"
    ] == "Locations"
    resp = authed.post(
        "/datasets/import-contract", data={"contract_json": exported}
    )
    assert resp.status_code == 302
    imported = max(
        store.list_datasets(db, user["id"]), key=lambda d: d["id"]
    )
    contract_in = store.get_dataset(db, imported["id"])["contract"]
    assert contract_in["expected_lists"] == {
        "Locations": ["North", "South"]
    }
    assert contract_in["cross_rules"][0]["expected_list"] == "Locations"
    clone_id = store.clone_dataset(db, dataset["id"], user["id"])
    cloned = store.get_dataset(db, clone_id)["contract"]
    assert cloned["expected_lists"] == {"Locations": ["North", "South"]}
    assert cloned["cross_rules"][1]["expected_list"] == "Locations"


def test_import_refuses_broken_list(authed, db):
    payload = {
        "format": "datawatch-contract",
        "version": 1,
        "name": "stock",
        "contract": contract(
            COUNT_RULE, expected_lists={"Locations": []}
        ),
    }
    resp = authed.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 400
    assert "expected group lists" in resp.get_data(as_text=True)


# ---- populate from last delivery -------------------------------------------


def make_dataset(db, contract_obj=None):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "stock", contract_obj or contract(COUNT_RULE)
    )
    return user_id, store.get_dataset(db, dataset_id)


def test_latest_group_values_sorted_capped_disclosed(db):
    _user_id, dataset = make_dataset(db)
    lines = ["location,sku,qty,status"]
    for i in range(205):
        lines.append(f"Loc{i:03d},A{i},1,paid")
    lines.append("Loc000,B1,1,paid")
    lines.append(",B2,1,paid")
    monitor.execute_run(
        db, dataset, "\n".join(lines) + "\n", "stock.csv"
    )
    values = store.latest_group_values(
        db, dataset["id"], dataset["contract"]
    )
    entry = values["location"]
    assert entry["total"] == 205
    assert len(entry["values"]) == engine.MAX_EXPECTED_GROUPS
    assert entry["values"] == sorted(entry["values"])
    assert entry["run_id"] is not None


def test_latest_group_values_empty_without_run(db):
    _user_id, dataset = make_dataset(db)
    assert store.latest_group_values(
        db, dataset["id"], dataset["contract"]
    ) == {}


def test_edit_page_offers_populate_with_counts(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    _user, dataset, _saved = saved_contract(authed, db)
    stored = store.get_dataset(db, dataset["id"])
    monitor.execute_run(
        db, stored,
        "location,sku,qty,status\nNorth,A1,1,paid\nSouth,B1,1,paid\n",
        "stock.csv",
    )
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert "Fill from last delivery" in page
    assert "lastDeliveryGroups" in page
    assert '"North"' in page and '"South"' in page
    # Populate fills the form only; the saved contract is unchanged
    # until the owner submits.
    _u, _d, saved = saved_contract(authed, db)
    assert saved["expected_lists"] == {"Locations": ["North", "South"]}


# ---- rename pairing ---------------------------------------------------------


def test_pairing_threshold_edges():
    assert engine.group_names_look_alike("North", "Nroth")
    assert engine.group_names_look_alike("North", "north")
    assert engine.group_names_look_alike("North-West", "north west")
    assert not engine.group_names_look_alike("Warehouse 9", "Warehouse 8")
    assert not engine.group_names_look_alike("North", "South")
    assert not engine.group_names_look_alike("A1", "A2")
    assert not engine.group_names_look_alike("North", "North")
    assert not engine.group_names_look_alike("East", "West")
    # Number-only differences are distinct groups, not typos.
    assert not engine.group_names_look_alike("Store 1001", "Store 1002")
    assert not engine.group_names_look_alike("FY2024", "FY2025")


def test_pairing_claims_each_arrival_once():
    pairs = engine.pair_group_renames(
        ["North", "Narth"], ["Nroth"]
    )
    assert len(pairs) == 1


def test_pairing_ambiguous_tie_pairs_nothing():
    # Two arrivals equally close to one missing group: guessing
    # would rename the wrong group, so nothing pairs.
    pairs = engine.pair_group_renames(
        ["North"], ["Narth", "Morth"]
    )
    assert pairs == {}


def test_missing_message_pairs_rename():
    result = engine.validate(
        [row("Nroth"), row("South", "B1")], contract(COUNT_RULE)
    )
    messages = [v["message"] for v in result["violations"]]
    assert any(
        "'Nroth' arrived instead and looks like a rename" in m
        for m in messages
    )


def test_no_pairing_when_nothing_looks_alike():
    result = engine.validate(
        [row("East"), row("South", "B1")], contract(COUNT_RULE)
    )
    assert not any(
        "rename" in v["message"] for v in result["violations"]
    )


def run_rename_delivery(db, dataset, text=None):
    return monitor.execute_run(
        db, dataset,
        text or (
            "location,sku,qty,status\n"
            "Nroth,A1,1,paid\nSouth,B1,1,paid\n"
        ),
        "stock.csv",
    )


def test_rename_suggestions_from_latest_run(db):
    _user_id, dataset = make_dataset(
        db, contract(COUNT_RULE, UNIQUE_RULE)
    )
    run_id, _result = run_rename_delivery(db, dataset)
    suggestions = store.group_rename_suggestions(
        db, dataset["id"], dataset["contract"]
    )
    # Two rules share the list; the rename is suggested once.
    assert len(suggestions) == 1
    assert suggestions[0]["list_name"] == "Locations"
    assert suggestions[0]["expected"] == "North"
    assert suggestions[0]["arrived"] == "Nroth"
    assert suggestions[0]["run_id"] == run_id
    assert suggestions[0]["rule_count"] == 2
    assert suggestions[0]["run_created_at"]


def test_accept_rename_named_list_audited(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = run_rename_delivery(db, dataset)
    version, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
    )
    assert error is None
    assert version == 2
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["expected_lists"] == {
        "Locations": ["Nroth", "South"]
    }
    audit = store.list_audit_log(
        db, dataset_id=dataset["id"],
        event_type="expected_group_renamed",
    )
    assert len(audit) == 1
    assert audit[0]["metadata"]["new_version_no"] == 2
    assert audit[0]["metadata"]["named_list"] is True
    # Values never enter the audit log.
    assert "Nroth" not in json.dumps(audit[0]["metadata"])
    assert "North" not in audit[0]["summary"]


def test_accept_rename_embedded_list(db):
    embedded = {
        "kind": "group_count_band", "group_by": "location",
        "min_rows": 1, "expected_groups": ["North", "South"],
    }
    user_id, dataset = make_dataset(
        db, contract(embedded, expected_lists=None)
    )
    run_id, _result = run_rename_delivery(db, dataset)
    version, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name=None, rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
    )
    assert error is None and version == 2
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"][0]["expected_groups"] == [
        "Nroth", "South",
    ]


def test_accept_rename_guards(db):
    user_id, dataset = make_dataset(db)
    run_id, _result = run_rename_delivery(db, dataset)
    # Not a current suggestion: arbitrary edits refused.
    _v, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="South", arrived="Suth", run_id=run_id,
    )
    assert "no longer suggested" in error
    # Stale run refused.
    _v, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id + 99,
    )
    assert "newer run" in error
    # Non-owner refused.
    other = store.create_user(db, "other", "hash")
    _v, error = store.accept_group_rename(
        db, dataset["id"], other,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
    )
    assert error == "Dataset not found."
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["expected_lists"] == {"Locations": ["North", "South"]}


def test_dataset_page_offers_and_accepts_rename(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    _user, dataset, _saved = saved_contract(authed, db)
    stored = store.get_dataset(db, dataset["id"])
    run_id, _result = run_rename_delivery(db, stored)
    page = authed.get(
        f"/datasets/{dataset['id']}"
    ).get_data(as_text=True)
    assert "Possible group renames" in page
    assert "Accept rename" in page
    resp = authed.post(
        f"/datasets/{dataset['id']}/group-renames",
        data={
            "list_name": "Locations",
            "rule_index": "0",
            "expected": "North",
            "arrived": "Nroth",
            "run_id": str(run_id),
        },
    )
    assert resp.status_code == 302
    _u, _d, saved = saved_contract(authed, db)
    assert saved["expected_lists"] == {"Locations": ["Nroth", "South"]}
    versions = store.list_contract_versions(
        db, dataset["id"], _user["id"]
    )
    assert len(versions) == 2
