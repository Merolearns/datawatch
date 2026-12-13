"""Track AA: grouped and filtered aggregates.

group_sum_equals judges each group's sum against a constant or a
per-group subtotal column; group_count_band judges rows per group;
sum, balance, and total band rules can count only rows matching a
filter, disclosed separately from blank or invalid skipped cells.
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
    return str(tmp_path / "grouped.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "group-user", "password": "password123"},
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


BOOKS = {
    "name": "books",
    "columns": [
        col("account"),
        col("amount", "number"),
        col("subtotal", "number"),
        col("debit", "number"),
        col("credit", "number"),
        col("status", allowed=["paid", "open", "void"]),
    ],
}


def only_rule(rule, contract=BOOKS):
    return dict(contract, cross_rules=[rule])


def full(**kw):
    row = {
        "account": "rent", "amount": "0", "subtotal": "0",
        "debit": "0", "credit": "0", "status": "paid",
    }
    row.update(kw)
    return row


GROUP_SUM = {
    "kind": "group_sum_equals",
    "column": "amount",
    "group_by": "account",
    "expected_column": "subtotal",
    "tolerance": 0.01,
}


# ---- group_sum_equals -----------------------------------------------------


def test_group_sum_subtotal_column_passes_per_group():
    rows = [
        full(account="rent", amount="100.10", subtotal="300.30"),
        full(account="rent", amount="200.20", subtotal="300.30"),
        full(account="fees", amount="5", subtotal="5"),
    ]
    result = engine.validate(rows, only_rule(GROUP_SUM))
    assert result["passed"] is True
    assert result["violations"] == []
    # One check per group judged.
    assert result["cross_checks_run"] == 2
    assert result["cross_errors"] == 0


def test_group_sum_flags_only_the_failing_group():
    rows = [
        full(account="rent", amount="100", subtotal="300"),
        full(account="rent", amount="150", subtotal="300"),
        full(account="fees", amount="5", subtotal="5"),
    ]
    result = engine.validate(rows, only_rule(GROUP_SUM))
    assert result["passed"] is False
    assert result["cross_errors"] == 1
    violation = result["violations"][0]
    assert violation["row"] is None
    assert violation["column"] == "amount"
    assert violation["rule"] == "group_sum_equals"
    assert "amount sums to 250 within account 'rent'" in (
        violation["message"]
    )
    assert "expected the subtotal subtotal 300" in violation["message"]
    assert "50 less than expected" in violation["message"]
    # File-level: no row blamed.
    assert result["bad_rows"] == []


def test_group_sum_constant_every_group_must_reach():
    rule = {
        "kind": "group_sum_equals", "column": "amount",
        "group_by": "account", "expected": 100,
    }
    rows = [
        full(account="rent", amount="60"),
        full(account="rent", amount="40"),
        full(account="fees", amount="90"),
    ]
    result = engine.validate(rows, only_rule(rule))
    assert result["cross_checks_run"] == 2
    assert result["cross_errors"] == 1
    assert "within account 'fees', expected 100" in (
        result["violations"][0]["message"]
    )


def test_group_sum_disagreeing_and_blank_subtotal_fail_visibly():
    rows = [
        full(account="rent", amount="100", subtotal="300"),
        full(account="rent", amount="100", subtotal="301"),
        full(account="fees", amount="5", subtotal=""),
        full(account="fees", amount="5", subtotal="n/a"),
    ]
    result = engine.validate(rows, only_rule(GROUP_SUM))
    assert result["cross_errors"] == 2
    by_column = {v["column"]: v["message"] for v in result["violations"]}
    assert set(by_column) == {"subtotal"}
    messages = " ".join(v["message"] for v in result["violations"])
    assert "must hold one subtotal for account 'rent'" in messages
    assert "2 different values (300, 301)" in messages
    assert "blank or invalid on every account 'fees' row" in messages


def test_group_sum_skips_blank_group_and_invalid_cells_disclosed():
    rows = [
        full(account="rent", amount="100", subtotal="100"),
        full(account="", amount="999", subtotal="999"),
        full(account="rent", amount="", subtotal="100"),
        full(account="rent", amount="oops", subtotal="100"),
    ]
    result = engine.validate(rows, only_rule(GROUP_SUM))
    assert result["cross_checks_run"] == 1
    # One ungroupable row plus two excluded amount cells.
    assert result["cross_skipped"] == 3
    cross = [v for v in result["violations"]
             if v["rule"] == "group_sum_equals"]
    assert cross == []


def test_group_failures_counted_exactly_per_group():
    rule = {
        "kind": "group_sum_equals", "column": "amount",
        "group_by": "account", "expected": 100,
    }
    rows = [
        full(account=f"acct-{i:03d}", amount="1") for i in range(60)
    ]
    result = engine.validate(rows, only_rule(rule))
    # One check and one error per failing group: counts stay exact
    # even though the retained list caps what is listed.
    assert result["cross_checks_run"] == 60
    assert result["cross_errors"] == 60


# ---- group_count_band -----------------------------------------------------


def test_group_count_band_flags_groups_outside_band():
    rule = {
        "kind": "group_count_band", "group_by": "account",
        "min_rows": 2, "max_rows": 3,
    }
    rows = (
        [full(account="rent")] * 2
        + [full(account="fees")]
        + [full(account="tax")] * 4
        + [full(account="")]
    )
    result = engine.validate([dict(r) for r in rows], only_rule(rule))
    assert result["cross_checks_run"] == 3
    assert result["cross_skipped"] == 1
    assert result["cross_errors"] == 2
    messages = " ".join(v["message"] for v in result["violations"])
    assert "account 'fees' has 1 row, below the expected minimum" in (
        messages
    )
    assert "account 'tax' has 4 rows, above the expected maximum" in (
        messages
    )
    assert all(v["column"] == "account" for v in result["violations"])


def test_group_rules_with_no_judgeable_groups_fail_visibly():
    for rule in (
        {"kind": "group_count_band", "group_by": "account",
         "min_rows": 1},
        {"kind": "group_sum_equals", "column": "amount",
         "group_by": "account", "expected": 0},
    ):
        for rows in ([full(account=""), full(account="")],):
            result = engine.validate(rows, only_rule(rule))
            assert result["cross_checks_run"] == 1
            assert result["cross_errors"] == 1
            assert "groups could be judged" in (
                result["violations"][0]["message"]
            )


# ---- filtered aggregates --------------------------------------------------


def test_filtered_sum_counts_only_matching_rows():
    rule = {
        "kind": "sum_equals", "column": "amount", "expected": 150,
        "filter_column": "status", "filter_values": ["paid"],
    }
    rows = [
        full(amount="100", status="paid"),
        full(amount="50", status="paid"),
        full(amount="999", status="open"),
        full(amount="", status="paid"),
    ]
    result = engine.validate(rows, only_rule(rule))
    # Blank amount is not required; paid sum is exactly 150.
    assert result["passed"] is True
    cross = [v for v in result["violations"] if v["rule"] == "sum_equals"]
    assert cross == []
    # One row filtered out, one blank cell skipped: separate counts.
    assert result["cross_filtered"] == 1
    assert result["cross_skipped"] == 1


def test_filtered_sum_failure_discloses_filter_and_skips():
    rule = {
        "kind": "sum_equals", "column": "amount", "expected": 200,
        "filter_column": "status",
        "filter_values": ["paid", "open"],
    }
    rows = [
        full(amount="100", status="paid"),
        full(amount="oops", status="open"),
        full(amount="999", status="void"),
    ]
    result = engine.validate(rows, only_rule(rule))
    violation = [v for v in result["violations"]
                 if v["rule"] == "sum_equals"][0]
    assert "amount sums to 100, expected 200" in violation["message"]
    assert "1 blank or invalid amount cell was excluded" in (
        violation["message"]
    )
    assert "only rows matching the filter counted, 1 row did not" in (
        violation["message"]
    )
    assert result["cross_filtered"] == 1
    assert result["cross_skipped"] == 1


def test_filtered_sum_no_matching_rows_fails_visibly():
    rule = {
        "kind": "sum_equals", "column": "amount", "expected": 200,
        "filter_column": "status", "filter_values": ["paid"],
    }
    rows = [full(amount="200", status="open")]
    result = engine.validate(rows, only_rule(rule))
    assert result["cross_errors"] == 1
    assert result["cross_filtered"] == 1
    assert "No rows matched the filter" in (
        result["violations"][0]["message"]
    )
    assert "could not run" in result["violations"][0]["message"]


def test_filtered_balance_and_total_band():
    contract = dict(BOOKS, cross_rules=[
        {
            "kind": "balance", "left": "debit", "right": "credit",
            "filter_column": "status", "filter_values": ["paid"],
        },
        {
            "kind": "total_band", "column": "amount",
            "min": 0, "max": 120,
            "filter_column": "status", "filter_values": ["paid"],
        },
    ])
    rows = [
        full(debit="50", credit="50", amount="100", status="paid"),
        full(debit="999", credit="1", amount="999", status="void"),
    ]
    result = engine.validate(rows, contract)
    assert result["passed"] is True
    assert result["cross_filtered"] == 2  # counted per rule


def test_filtered_sum_total_column_reads_matching_rows_only():
    rule = {
        "kind": "sum_equals", "column": "amount",
        "expected_column": "subtotal",
        "filter_column": "status", "filter_values": ["paid"],
    }
    rows = [
        full(amount="100", subtotal="100", status="paid"),
        full(amount="50", subtotal="999", status="open"),
    ]
    result = engine.validate(rows, only_rule(rule))
    assert result["cross_errors"] == 0
    assert result["cross_filtered"] == 1


def test_missing_filter_column_skips_rule_whole():
    rule = {
        "kind": "sum_equals", "column": "amount", "expected": 1,
        "filter_column": "status", "filter_values": ["paid"],
    }
    contract = {
        "name": "x",
        "columns": [col("amount", "number")],
        "cross_rules": [rule],
    }
    # status is not a contract column, so this contract cannot save;
    # simulate arrival without the column through resolved headers
    # by validating a contract where status exists but file lacks it.
    contract = only_rule(rule)
    rows = [{"account": "rent", "amount": "5", "subtotal": "5",
             "debit": "0", "credit": "0"}]
    result = engine.validate(rows, contract)
    # Missing status column flags itself; the sum rule stays silent.
    assert [v for v in result["violations"]
            if v["rule"] == "sum_equals"] == []
    assert result["cross_filtered"] == 0


# ---- validation -----------------------------------------------------------


@pytest.mark.parametrize("rule,match", [
    ({"kind": "group_sum_equals", "column": "amount",
      "group_by": "amount", "expected": 1}, "two different columns"),
    ({"kind": "group_sum_equals", "column": "account",
      "group_by": "status", "expected": 1}, "needs numeric columns"),
    ({"kind": "group_sum_equals", "column": "amount",
      "group_by": "account"}, "exactly one expected subtotal"),
    ({"kind": "group_sum_equals", "column": "amount",
      "group_by": "account", "expected": 1,
      "expected_column": "subtotal"}, "exactly one expected subtotal"),
    ({"kind": "group_sum_equals", "column": "amount",
      "group_by": "account", "expected_column": "account"},
     "different from the summed column"),
    ({"kind": "group_count_band", "group_by": "account"},
     "needs a minimum, a maximum, or both"),
    ({"kind": "group_count_band", "group_by": "account",
      "min_rows": 0}, "checks nothing"),
    ({"kind": "group_count_band", "group_by": "account",
      "min_rows": 5, "max_rows": 2}, "minimum is above its maximum"),
    ({"kind": "group_count_band", "group_by": "account",
      "min_rows": 1.5}, "whole number"),
    ({"kind": "sum_equals", "column": "amount", "expected": 1,
      "filter_column": "status"}, "both a filter column"),
    ({"kind": "sum_equals", "column": "amount", "expected": 1,
      "filter_values": ["paid"]}, "both a filter column"),
    ({"kind": "sum_equals", "column": "amount", "expected": 1,
      "filter_column": "status", "filter_values": []},
     "Filter values must be"),
    ({"kind": "sum_equals", "column": "amount", "expected": 1,
      "filter_column": "status",
      "filter_values": ["paid", "paid"]}, "Filter values must be"),
    ({"kind": "sum_equals", "column": "amount", "expected": 1,
      "filter_column": "status", "filter_values": ["refunded"]},
     "not one of 'status''s allowed values"),
    ({"kind": "sum_equals", "column": "amount", "expected": 1,
      "filter_column": "nope", "filter_values": ["paid"]},
     "unknown column"),
    ({"kind": "group_unique", "column": "account",
      "group_by": "status", "filter_column": "status",
      "filter_values": ["paid"]}, "Only sum, balance, and total band"),
    ({"kind": "group_sum_equals", "column": "amount",
      "group_by": "account", "expected": 1,
      "filter_column": "status", "filter_values": ["paid"]},
     "Only sum, balance, and total band"),
])
def test_validate_contract_rejects_grouped_filter_nonsense(rule, match):
    with pytest.raises(ValueError, match=match):
        engine.validate_contract(only_rule(rule))


def test_describe_grouped_and_filtered_rules_plain_words():
    assert engine.describe_cross_rule(GROUP_SUM) == (
        "amount sums to the subtotal subtotal within each account "
        "(tolerance 0.01)"
    )
    assert engine.describe_cross_rule({
        "kind": "group_sum_equals", "column": "amount",
        "group_by": "account", "expected": 100,
    }) == "amount sums to 100 within each account"
    assert engine.describe_cross_rule({
        "kind": "group_count_band", "group_by": "account",
        "min_rows": 1, "max_rows": 5,
    }) == "rows per account between 1 and 5"
    assert engine.describe_cross_rule({
        "kind": "sum_equals", "column": "amount", "expected": 150,
        "filter_column": "status", "filter_values": ["paid"],
    }) == (
        "amount sums to 150 counting only rows where status is 'paid'"
    )
    assert engine.describe_cross_rule({
        "kind": "balance", "left": "debit", "right": "credit",
        "filter_column": "status",
        "filter_values": ["paid", "open"],
        "severity": "warning",
    }) == (
        "debit and credit sums balance counting only rows where "
        "status is one of 'paid', 'open' (warning)"
    )


# ---- severity and acknowledge ---------------------------------------------


def test_group_rule_warning_severity_passes_with_warnings():
    rule = dict(GROUP_SUM, severity="warning")
    rows = [full(account="rent", amount="1", subtotal="2")]
    result = engine.validate(rows, only_rule(rule))
    assert result["passed"] is True
    assert result["passed_with_warnings"] is True
    assert result["summary"] == {"errors": 0, "warnings": 1}
    assert result["cross_warnings"] == 1


def test_warning_group_rule_acknowledgeable_whole_rule(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = ["group_sum_equals_column"]
    form["rule_left"] = ["amount"]
    form["rule_right"] = ["account"]
    form["rule_result"] = ["subtotal"]
    form["rule_severity"] = ["warning"]
    for key in ("rule_op", "rule_tolerance", "rule_relative_tolerance",
                "rule_when_value", "rule_expected", "rule_min",
                "rule_max", "rule_filter_column", "rule_filter_values"):
        form[key] = [form[key][0]] if form.get(key) else [""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 302
    user = store.get_user(db, "group-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    csv_text = (
        "account,amount,subtotal,debit,credit,status\n"
        "rent,1,2,0,0,paid\n"
    )
    resp = authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "books.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code in (200, 302)
    run = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    assert run["warnings"] == 1
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset["id"], user["id"], "amount", "group_sum_equals",
        run_id=run["id"],
    )
    assert error is None and ack_id is not None
    # Next delivery: the acknowledged warning weighs zero.
    authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "books.csv")},
        content_type="multipart/form-data",
    )
    run2 = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    assert run2["warnings"] == 0
    assert run2["acknowledged_warnings"] == 1


# ---- sanitize, diff, builder, export/import -------------------------------

RULES = [
    GROUP_SUM,
    {"kind": "group_count_band", "group_by": "account",
     "min_rows": 1, "max_rows": 10},
    {"kind": "sum_equals", "column": "amount", "expected": 150,
     "filter_column": "status", "filter_values": ["paid", "open"]},
]


def test_sanitize_whitelists_grouped_and_filtered_rules():
    names = {c["name"] for c in BOOKS["columns"]}
    raw = [dict(rule, bogus="drop me") for rule in RULES]
    assert checker.sanitize_cross_rules(raw, names) == RULES
    # Unknown filter column drops the rule whole.
    bad = [dict(RULES[2], filter_column="nope")]
    assert checker.sanitize_cross_rules(bad, names) == []


def test_version_diff_reports_grouped_rule_changes():
    before = dict(BOOKS)
    after = dict(BOOKS, cross_rules=RULES)
    diff = contract_diff.contract_diff(before, after)
    assert diff["cross_rules_added"] == [
        engine.describe_cross_rule(rule) for rule in RULES
    ]
    back = contract_diff.contract_diff(after, before)
    assert back["cross_rules_removed"] == diff["cross_rules_added"]


BUILDER_FORM = {
    "dataset_name": "books",
    "contract_origin": "manual",
    "template_slug": "",
    "template_variant": "full",
    "example_slug": "",
    "col_name": ["account", "amount", "subtotal", "debit", "credit",
                 "status"],
    "col_type": ["string", "number", "number", "number", "number",
                 "string"],
    "col_required": ["no"] * 6,
    "col_unique": ["no"] * 6,
    "col_min": [""] * 6,
    "col_max": [""] * 6,
    "col_pattern": [""] * 6,
    "col_allowed": ["", "", "", "", "", "paid, open, void"],
    "col_aliases": [""] * 6,
    "col_date_format": [""] * 6,
    "rule_kind": ["group_sum_equals_column", "group_count_band",
                  "sum_equals", ""],
    "rule_left": ["amount", "account", "amount", "amount"],
    "rule_op": ["lte"] * 4,
    "rule_right": ["account", "account", "account", "account"],
    "rule_result": ["subtotal", "", "", ""],
    "rule_tolerance": ["0.01", "", "", ""],
    "rule_relative_tolerance": [""] * 4,
    "rule_when_value": [""] * 4,
    "rule_expected": ["", "", "150", ""],
    "rule_min": ["", "1", "", ""],
    "rule_max": ["", "10", "", ""],
    "rule_severity": ["error"] * 4,
    "rule_filter_column": ["", "", "status", ""],
    "rule_filter_values": ["", "", "paid, open", ""],
}


def test_builder_round_trip_saves_grouped_and_filtered_rules(authed, db):
    resp = authed.post("/datasets/new", data=BUILDER_FORM)
    assert resp.status_code == 302
    user = store.get_user(db, "group-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == RULES
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert 'value="group_sum_equals_column" selected' in page
    assert 'value="group_count_band" selected' in page
    assert 'value="paid, open"' in page
    detail = authed.get(
        f"/datasets/{dataset['id']}"
    ).get_data(as_text=True)
    assert "amount sums to the subtotal subtotal within each account" in (
        detail
    )
    assert "counting only rows where status is one of" in detail


def test_builder_group_sum_constant_and_filter_errors(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = ["group_sum_equals"]
    form["rule_left"] = ["amount"]
    form["rule_right"] = ["account"]
    form["rule_result"] = [""]
    form["rule_expected"] = ["100"]
    form["rule_tolerance"] = [""]
    for key in ("rule_op", "rule_relative_tolerance",
                "rule_when_value", "rule_min", "rule_max",
                "rule_severity", "rule_filter_column",
                "rule_filter_values"):
        form[key] = [form[key][0]]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 302
    user = store.get_user(db, "group-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == [{
        "kind": "group_sum_equals", "column": "amount",
        "group_by": "account", "expected": 100.0,
    }]
    # Filter values without a filter column block plainly.
    form["rule_kind"] = ["sum_equals"]
    form["rule_expected"] = ["100"]
    form["rule_filter_values"] = ["paid"]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "both a filter column" in resp.get_data(as_text=True)
    # Filter on a non-filterable kind blocks plainly.
    form["rule_kind"] = ["group_count_band"]
    form["rule_left"] = ["account"]
    form["rule_min"] = ["1"]
    form["rule_filter_column"] = ["status"]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "Only sum, balance, and total band" in (
        resp.get_data(as_text=True)
    )


def test_builder_unfinished_filter_row_not_dropped(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = [""]
    for key in ("rule_left", "rule_op", "rule_right", "rule_result",
                "rule_tolerance", "rule_relative_tolerance",
                "rule_when_value", "rule_expected", "rule_min",
                "rule_max", "rule_severity", "rule_filter_column"):
        form[key] = [form[key][0]]
    form["rule_filter_values"] = ["paid"]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "unfinished" in resp.get_data(as_text=True)
    user = store.get_user(db, "group-user")
    assert store.list_datasets(db, user["id"]) == []


def test_export_import_and_clone_keep_grouped_rules(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "group-user")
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


def test_run_page_shows_group_failures_and_filter_note(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "group-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    csv_text = (
        "account,amount,subtotal,debit,credit,status\n"
        "rent,100,300,0,0,paid\n"
        "rent,50,300,0,0,void\n"
    )
    resp = authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "books.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code in (200, 302)
    run = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    # Group sum fails (150 vs 300); filtered sum counts paid only
    # (100 vs 150) and also fails; group count passes.
    assert run["errors"] == 2
    assert run["bad_rows"] == []
    assert run["cross_filtered"] == 1
    page = authed.get(f"/runs/{run['id']}").get_data(as_text=True)
    assert "amount sums to 150 within account" in page
    assert "not match a whole-file rule filter" in page


def test_zero_filter_matches_fail_balance_and_band_too():
    # Balance would pass 0 = 0 and a band containing zero would
    # pass; a dead filter must fail visibly on every kind.
    for rule in (
        {"kind": "balance", "left": "debit", "right": "credit",
         "filter_column": "status", "filter_values": ["paid"]},
        {"kind": "total_band", "column": "amount", "min": 0,
         "filter_column": "status", "filter_values": ["paid"]},
        {"kind": "sum_equals", "column": "amount", "expected": 0,
         "filter_column": "status", "filter_values": ["paid"]},
    ):
        result = engine.validate(
            [full(status="open")], only_rule(rule)
        )
        assert result["cross_errors"] == 1, rule["kind"]
        assert "No rows matched the filter" in (
            result["violations"][0]["message"]
        )


def test_blank_filter_cell_counts_as_skipped_not_filtered():
    rule = {
        "kind": "sum_equals", "column": "amount", "expected": 100,
        "filter_column": "status", "filter_values": ["paid"],
    }
    rows = [
        full(amount="100", status="paid"),
        full(amount="999", status=""),
        full(amount="999", status="open"),
    ]
    result = engine.validate(rows, only_rule(rule))
    assert result["cross_errors"] == 0
    # Blank filter cell is broken data (skipped); the open row is
    # a chosen exclusion (filtered).
    assert result["cross_skipped"] == 1
    assert result["cross_filtered"] == 1
