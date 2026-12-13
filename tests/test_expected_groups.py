"""Track AC: expected groups and group filters.

Grouped rules can list groups that must arrive in every delivery,
so a missing location flags by name instead of passing silently;
strict mode also flags arrived groups outside the list. Group
kinds accept the same row filter as whole-file aggregates, and
builder value lists go one per line so commas in values work.
"""

import io
import json

import pytest

import checker
import contract_diff
import engine
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "expected.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "expected-user", "password": "password123"},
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
        col("channel"),
    ],
}


def only_rule(rule, contract=STOCK):
    return dict(contract, cross_rules=[rule])


def full(**kw):
    row = {
        "location": "North", "sku": "A1", "qty": "1",
        "status": "paid", "channel": "direct",
    }
    row.update(kw)
    return row


COUNT_BAND = {
    "kind": "group_count_band",
    "group_by": "location",
    "min_rows": 1,
    "max_rows": 10,
    "expected_groups": ["North", "South"],
}


# ---- expected groups ------------------------------------------------------


def test_missing_expected_group_flags_by_name():
    result = engine.validate([full()], only_rule(COUNT_BAND))
    assert result["passed"] is False
    assert result["cross_errors"] == 1
    # One judged group plus one presence check per listed group.
    assert result["cross_checks_run"] == 3
    violation = result["violations"][0]
    assert violation["row"] is None
    assert violation["column"] == "location"
    assert violation["value"] == "South"
    assert "expected in every delivery" in violation["message"]
    assert "'South'" in violation["message"]


def test_all_expected_groups_present_passes():
    rows = [full(), full(location="South", sku="B1")]
    result = engine.validate(rows, only_rule(COUNT_BAND))
    assert result["passed"] is True
    assert result["violations"] == []
    # Two judged groups plus two presence checks.
    assert result["cross_checks_run"] == 4


def test_unlisted_group_judged_normally_without_strict():
    rows = [
        full(), full(location="South", sku="B1"),
        full(location="East", sku="C1"),
    ]
    result = engine.validate(rows, only_rule(COUNT_BAND))
    assert result["passed"] is True
    assert result["cross_checks_run"] == 5


def test_strict_mode_flags_unlisted_group():
    rule = dict(COUNT_BAND, strict_groups=True)
    rows = [
        full(), full(location="South", sku="B1"),
        full(location="East", sku="C1"),
    ]
    result = engine.validate(rows, only_rule(rule))
    assert result["passed"] is False
    assert result["cross_errors"] == 1
    # Three judged, two presence, one strict check.
    assert result["cross_checks_run"] == 6
    violation = result["violations"][0]
    assert violation["column"] == "location"
    assert violation["value"] == "East"
    assert "not in the expected group list" in violation["message"]


def test_empty_file_names_every_missing_group():
    result = engine.validate([], only_rule(COUNT_BAND))
    assert result["passed"] is False
    assert result["cross_errors"] == 2
    assert result["cross_checks_run"] == 2
    assert {
        v["value"] for v in result["violations"]
        if v["rule"] == "group_count_band"
    } == {"North", "South"}


def test_group_sum_missing_and_failing_groups_both_flag():
    rule = {
        "kind": "group_sum_equals", "column": "qty",
        "group_by": "location", "expected": 10,
        "expected_groups": ["North", "South"],
    }
    result = engine.validate(
        [full(qty="4")], only_rule(rule)
    )
    assert result["cross_errors"] == 2
    messages = [v["message"] for v in result["violations"]]
    assert any("sums to 4 within location 'North'" in m
               for m in messages)
    assert any("'South' is expected" in m for m in messages)
    assert result["cross_checks_run"] == 3


def test_group_unique_expected_group_missing():
    rule = {
        "kind": "group_unique", "column": "sku",
        "group_by": "location",
        "expected_groups": ["North", "South"],
    }
    rows = [full(), full(sku="A2")]
    result = engine.validate(rows, only_rule(rule))
    assert result["cross_errors"] == 1
    violation = result["violations"][0]
    assert violation["column"] == "location"
    assert violation["value"] == "South"
    # Two judged rows plus two presence checks.
    assert result["cross_checks_run"] == 4


def test_group_arrived_even_when_value_cell_blank():
    rule = {
        "kind": "group_unique", "column": "sku",
        "group_by": "location",
        "expected_groups": ["North", "South"],
    }
    rows = [full(), full(location="South", sku="")]
    result = engine.validate(rows, only_rule(rule))
    # South arrived; its blank sku is a column matter, not absence.
    assert result["cross_errors"] == 0
    assert result["passed"] is True


def test_missing_group_message_discloses_blank_group_rows():
    rows = [full(), full(location="", sku="B1"),
            full(location="", sku="B2")]
    result = engine.validate(rows, only_rule(COUNT_BAND))
    assert result["cross_errors"] == 1
    message = result["violations"][0]["message"]
    assert "no rows for it were counted in this file" in message
    assert "2 rows had a blank or invalid location" in message
    assert result["cross_skipped"] == 2


def test_missing_group_warning_severity_passes_with_warnings():
    rule = dict(COUNT_BAND, severity="warning")
    result = engine.validate([full()], only_rule(rule))
    assert result["passed"] is True
    assert result["passed_with_warnings"] is True
    assert result["summary"] == {"errors": 0, "warnings": 1}
    assert result["cross_warnings"] == 1


# ---- group filters --------------------------------------------------------


def test_group_sum_filter_counts_only_matching_rows():
    rule = {
        "kind": "group_sum_equals", "column": "qty",
        "group_by": "location", "expected": 10,
        "filter_column": "status", "filter_values": ["paid"],
    }
    rows = [
        full(qty="6", status="paid"),
        full(qty="4", status="paid"),
        full(qty="99", status="void"),
        full(location="South", qty="10", status="paid"),
        full(location="South", qty="5", status=""),
    ]
    result = engine.validate(rows, only_rule(rule))
    assert result["passed"] is True
    assert result["cross_filtered"] == 1
    # Blank filter cell is skipped, not filtered.
    assert result["cross_skipped"] == 1
    assert result["cross_checks_run"] == 2


def test_group_count_band_filter_and_expected_together():
    rule = dict(
        COUNT_BAND,
        filter_column="status", filter_values=["paid"],
    )
    rows = [
        full(status="paid"),
        full(location="South", sku="B1", status="void"),
    ]
    result = engine.validate(rows, only_rule(rule))
    # South arrived only on a void row, so no counted South rows:
    # missing, with the filter exclusion disclosed.
    assert result["cross_errors"] == 1
    violation = result["violations"][0]
    assert violation["value"] == "South"
    assert "only rows matching the filter counted" in (
        violation["message"]
    )
    assert result["cross_filtered"] == 1


def test_group_unique_filter_scopes_repeats():
    rule = {
        "kind": "group_unique", "column": "sku",
        "group_by": "location",
        "filter_column": "status", "filter_values": ["paid"],
    }
    rows = [
        full(sku="A1", status="paid"),
        full(sku="A1", status="void"),
        full(sku="A1", status="paid"),
    ]
    result = engine.validate(rows, only_rule(rule))
    # Only the two paid rows judge; the second repeats.
    assert result["cross_errors"] == 1
    assert result["cross_checks_run"] == 2
    assert result["cross_filtered"] == 1
    assert result["violations"][0]["row"] == 3


def test_zero_filter_matches_fail_every_group_kind():
    rules = [
        {"kind": "group_unique", "column": "sku",
         "group_by": "location",
         "filter_column": "status", "filter_values": ["paid"]},
        {"kind": "group_sum_equals", "column": "qty",
         "group_by": "location", "expected": 0,
         "filter_column": "status", "filter_values": ["paid"]},
        {"kind": "group_count_band", "group_by": "location",
         "min_rows": 0, "max_rows": 10,
         "filter_column": "status", "filter_values": ["paid"]},
    ]
    for rule in rules:
        result = engine.validate(
            [full(status="open")], only_rule(rule)
        )
        assert result["cross_errors"] == 1, rule["kind"]
        assert result["cross_checks_run"] == 1, rule["kind"]
        assert "No rows matched the filter" in (
            result["violations"][0]["message"]
        )
        assert result["cross_filtered"] == 1


# ---- validation -----------------------------------------------------------


@pytest.mark.parametrize("rule, message", [
    ({"kind": "sum_equals", "column": "qty", "expected": 1,
      "expected_groups": ["North"]},
     "Only grouped rules"),
    (dict(COUNT_BAND, expected_groups=None, strict_groups=True),
     "Strict groups needs"),
    (dict(COUNT_BAND, strict_groups=False),
     "Strict groups is either on"),
    (dict(COUNT_BAND, expected_groups=[]),
     "Expected groups must be"),
    (dict(COUNT_BAND, expected_groups=["North", "North"]),
     "Expected groups must be"),
    (dict(COUNT_BAND, expected_groups=[""]),
     "Expected groups must be"),
    (dict(COUNT_BAND,
          expected_groups=[f"g{i}" for i in range(201)]),
     "Expected groups must be"),
    ({"kind": "group_count_band", "group_by": "status",
      "min_rows": 1, "expected_groups": ["shipped"]},
     "could never arrive"),
    (dict(COUNT_BAND, filter_column="location",
          filter_values=["North"]),
     "excluded by this rule's own filter"),
    (dict(COUNT_BAND, filter_column="status",
          filter_values=["shipped"]),
     "no clean row could ever count"),
])
def test_expected_group_validation_matrix(rule, message):
    rule = {k: v for k, v in rule.items() if v is not None}
    with pytest.raises(ValueError, match=message):
        engine.validate_contract(only_rule(rule))


def test_describe_expected_groups_strict_and_filter():
    rule = dict(
        COUNT_BAND,
        strict_groups=True,
        filter_column="status", filter_values=["paid"],
        severity="warning",
    )
    assert engine.describe_cross_rule(rule) == (
        "rows per location between 1 and 10 counting only rows "
        "where status is 'paid'; expects location 'North', "
        "'South' every delivery; unlisted groups flag (warning)"
    )
    many = dict(
        COUNT_BAND,
        expected_groups=[f"g{i}" for i in range(7)],
    )
    assert "and 2 more" in engine.describe_cross_rule(many)


# ---- sanitize, diff -------------------------------------------------------


RULES = [
    dict(COUNT_BAND, strict_groups=True,
         filter_column="status", filter_values=["paid"]),
    {"kind": "group_unique", "column": "sku",
     "group_by": "location",
     "expected_groups": ["North, HQ", "South"],
     "filter_column": "channel", "filter_values": ["paid, late"]},
]


def test_sanitize_whitelists_expected_groups_and_group_filters():
    names = {c["name"] for c in STOCK["columns"]}
    raw = [dict(rule, bogus="drop me") for rule in RULES]
    assert checker.sanitize_cross_rules(raw, names) == RULES
    # strict_groups false is dropped, never stored.
    raw = [dict(RULES[0], strict_groups=False)]
    cleaned = checker.sanitize_cross_rules(raw, names)
    assert "strict_groups" not in cleaned[0]


def test_version_diff_reports_expected_group_changes():
    before = dict(STOCK)
    after = dict(STOCK, cross_rules=RULES)
    diff = contract_diff.contract_diff(before, after)
    assert diff["cross_rules_added"] == [
        engine.describe_cross_rule(rule) for rule in RULES
    ]
    assert "expects location 'North', 'South'" in (
        diff["cross_rules_added"][0]
    )


# ---- builder, export/import, acknowledge ----------------------------------

BUILDER_FORM = {
    "dataset_name": "stock",
    "contract_origin": "manual",
    "template_slug": "",
    "template_variant": "full",
    "example_slug": "",
    "col_name": ["location", "sku", "qty", "status", "channel"],
    "col_type": ["string", "string", "number", "string", "string"],
    "col_required": ["no"] * 5,
    "col_unique": ["no"] * 5,
    "col_min": [""] * 5,
    "col_max": [""] * 5,
    "col_pattern": [""] * 5,
    "col_allowed": ["", "", "", "paid, open, void", ""],
    "col_aliases": [""] * 5,
    "col_date_format": [""] * 5,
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
    "rule_filter_column": ["status", "channel", ""],
    "rule_filter_values": ["paid", "paid, late", ""],
    "rule_expected_groups": ["North\nSouth", "North, HQ\nSouth", ""],
    "rule_strict_groups": ["yes", "", ""],
}


def test_builder_round_trip_expected_groups_and_comma_values(authed, db):
    resp = authed.post("/datasets/new", data=BUILDER_FORM)
    assert resp.status_code == 302
    user = store.get_user(db, "expected-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == RULES
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert "North\nSouth</textarea>" in page
    assert "North, HQ\nSouth</textarea>" in page
    assert "paid, late</textarea>" in page
    detail = authed.get(
        f"/datasets/{dataset['id']}"
    ).get_data(as_text=True)
    assert "expects location &#39;North&#39;, &#39;South&#39;" in detail
    assert "unlisted groups flag" in detail


def test_builder_expected_group_errors_block_plainly(authed, db):
    form = dict(BUILDER_FORM)
    # Expected groups on a non-grouped kind.
    form["rule_kind"] = ["sum_equals"]
    form["rule_left"] = ["qty"]
    form["rule_expected"] = ["10"]
    for key in list(form):
        if key.startswith("rule_") and len(form[key]) == 3:
            form[key] = [form[key][0]]
    form["rule_expected_groups"] = ["North"]
    form["rule_strict_groups"] = [""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "Only grouped rules can expect named groups" in (
        resp.get_data(as_text=True)
    )
    # Strict without a list.
    form["rule_kind"] = ["group_count_band"]
    form["rule_left"] = ["location"]
    form["rule_min"] = ["1"]
    form["rule_max"] = ["10"]
    form["rule_expected_groups"] = [""]
    form["rule_strict_groups"] = ["yes"]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "Strict groups needs the expected group list" in (
        resp.get_data(as_text=True)
    )
    user = store.get_user(db, "expected-user")
    assert store.list_datasets(db, user["id"]) == []


def test_builder_unfinished_expected_row_not_dropped(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = [""]
    for key in list(form):
        if key.startswith("rule_") and len(form[key]) == 3:
            form[key] = [form[key][0]]
    form["rule_filter_column"] = [""]
    form["rule_filter_values"] = [""]
    form["rule_expected_groups"] = ["North"]
    form["rule_strict_groups"] = [""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "unfinished" in resp.get_data(as_text=True)
    user = store.get_user(db, "expected-user")
    assert store.list_datasets(db, user["id"]) == []


def test_export_import_and_clone_keep_expected_groups(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "expected-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    exported = authed.get(
        f"/datasets/{dataset['id']}/contract.json"
    ).get_data(as_text=True)
    payload = json.loads(exported)
    assert payload["contract"]["cross_rules"] == RULES
    resp = authed.post(
        "/datasets/import-contract", data={"contract_json": exported}
    )
    assert resp.status_code == 302
    imported = max(
        store.list_datasets(db, user["id"]), key=lambda d: d["id"]
    )
    contract = store.get_dataset(db, imported["id"])["contract"]
    assert contract["cross_rules"] == RULES
    clone_id = store.clone_dataset(db, dataset["id"], user["id"])
    contract = store.get_dataset(db, clone_id)["contract"]
    assert contract["cross_rules"] == RULES


def test_missing_group_warning_acknowledgeable_whole_rule(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = ["group_count_band"]
    for key in list(form):
        if key.startswith("rule_") and len(form[key]) == 3:
            form[key] = [form[key][0]]
    form["rule_severity"] = ["warning"]
    form["rule_filter_column"] = [""]
    form["rule_filter_values"] = [""]
    form["rule_strict_groups"] = [""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 302
    user = store.get_user(db, "expected-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    csv_text = (
        "location,sku,qty,status\n"
        "North,A1,1,paid\n"
    )
    authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "stock.csv")},
        content_type="multipart/form-data",
    )
    run = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    assert run["warnings"] == 1
    page = authed.get(f"/runs/{run['id']}").get_data(as_text=True)
    assert "expected in every delivery" in page
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset["id"], user["id"], "location",
        "group_count_band", run_id=run["id"],
    )
    assert error is None and ack_id is not None
    authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "stock.csv")},
        content_type="multipart/form-data",
    )
    run2 = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    assert run2["warnings"] == 0
    assert run2["acknowledged_warnings"] == 1


def test_zero_match_filter_with_expected_list_keeps_denominator():
    rule = dict(
        COUNT_BAND,
        filter_column="status", filter_values=["paid"],
    )
    result = engine.validate(
        [full(status="open")], only_rule(rule)
    )
    # Both expected groups missing: two presence checks, the
    # same as an empty delivery, not one collapsed check.
    assert result["cross_errors"] == 2
    assert result["cross_checks_run"] == 2
    assert all(
        "no rows matched the filter" in v["message"]
        for v in result["violations"]
        if v["rule"] == "group_count_band"
    )


def test_missing_group_column_still_names_expected_groups():
    rows = [{"sku": "A1", "qty": "1", "status": "paid",
             "channel": "direct"}]
    result = engine.validate(rows, only_rule(COUNT_BAND))
    missing = [
        v for v in result["violations"]
        if v["rule"] == "group_count_band"
    ]
    assert {v["value"] for v in missing} == {"North", "South"}
    assert result["cross_checks_run"] == 2


def test_unrepresentable_values_rejected_at_validation():
    for rule in (
        dict(COUNT_BAND, expected_groups=["North\nSouth"]),
        dict(COUNT_BAND, expected_groups=[" South"]),
        dict(COUNT_BAND, filter_column="status",
             filter_values=["paid\nopen"]),
    ):
        with pytest.raises(ValueError, match="line breaks"):
            engine.validate_contract(only_rule(rule))


def test_sanitize_drops_rule_it_would_weaken():
    names = {c["name"] for c in STOCK["columns"]}
    raw = [{"kind": "sum_equals", "column": "qty", "expected": 1,
            "expected_groups": ["North"]}]
    assert checker.sanitize_cross_rules(raw, names) == []
    raw = [dict(COUNT_BAND, strict_groups=True,
                expected_groups=None)]
    raw[0] = {k: v for k, v in raw[0].items() if v is not None}
    assert checker.sanitize_cross_rules(raw, names) == []
