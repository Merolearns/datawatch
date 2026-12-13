"""Track Y: aggregate and cross-row rules over the whole file.

Sum-equals (constant or total column), balance, total band, row
count band, and group-unique, extending the cross_rules system.
Aggregate violations are file-level: no row is blamed, the clean/bad
split is untouched, and the delivery still fails. Sums skip blank
and type-invalid cells like a spreadsheet SUM, disclosed in the
message and in cross_skipped.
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
    return str(tmp_path / "aggregate.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "agg-user", "password": "password123"},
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


LEDGER = {
    "name": "ledger",
    "columns": [
        col("amount", "number"),
        col("invoice_total", "number"),
        col("debit", "number"),
        col("credit", "number"),
        col("sku"),
        col("location"),
    ],
    "cross_rules": [
        {
            "kind": "sum_equals",
            "column": "amount",
            "expected_column": "invoice_total",
            "tolerance": 0.01,
        },
        {"kind": "balance", "left": "debit", "right": "credit"},
        {"kind": "row_count_band", "min_rows": 2, "max_rows": 10},
        {"kind": "group_unique", "column": "sku", "group_by": "location"},
        {"kind": "total_band", "column": "amount", "min": 0, "max": 500},
    ],
}

GOOD_ROWS = [
    {
        "amount": "100.10", "invoice_total": "300.30", "debit": "50",
        "credit": "50", "sku": "A", "location": "WH1",
    },
    {
        "amount": "200.20", "invoice_total": "300.30", "debit": "25",
        "credit": "25", "sku": "A", "location": "WH2",
    },
]


def only_rule(contract, rule):
    return dict(contract, cross_rules=[rule])


def full(**kw):
    """A complete ledger row; override the cells a test cares about."""
    row = {
        "amount": "0", "invoice_total": "0", "debit": "0",
        "credit": "0", "sku": "A", "location": "WH1",
    }
    row.update(kw)
    return row


# ---- engine evaluation ----------------------------------------------------


def test_clean_file_passes_with_aggregate_checks_counted():
    result = engine.validate([dict(r) for r in GOOD_ROWS], LEDGER)
    assert result["passed"] is True
    assert result["violations"] == []
    # sum, balance, row count, total band judge once each;
    # group-unique judges both rows.
    assert result["cross_checks_run"] == 6
    assert result["cross_errors"] == 0
    assert result["cross_skipped"] == 0


def test_sum_equals_constant_exact_decimal_and_tolerance_edge():
    contract = only_rule(
        LEDGER,
        {"kind": "sum_equals", "column": "amount", "expected": 0.3},
    )
    rows = [full(amount="0.10")] * 3
    # 0.10 + 0.10 + 0.10 is exactly 0.30, no float noise.
    assert engine.validate([dict(r) for r in rows], contract)["passed"]
    contract = only_rule(
        LEDGER,
        {
            "kind": "sum_equals", "column": "amount",
            "expected": 100, "tolerance": 0.01,
        },
    )
    edge = [full(amount="99.99")]
    assert engine.validate(edge, contract)["passed"]
    over = [full(amount="99.98")]
    result = engine.validate(over, contract)
    assert result["passed"] is False
    violation = result["violations"][0]
    assert violation["row"] is None
    assert violation["column"] == "amount"
    assert violation["rule"] == "sum_equals"
    assert "amount sums to 99.98, expected 100" in violation["message"]
    assert "0.02 less than expected" in violation["message"]
    assert "tolerance 0.01" in violation["message"]
    # File-level: no row is blamed, clean split untouched.
    assert result["bad_rows"] == []
    assert result["summary"] == {"errors": 1, "warnings": 0}


def test_sum_skips_blank_and_invalid_cells_with_disclosure():
    contract = only_rule(
        LEDGER,
        {"kind": "sum_equals", "column": "amount", "expected": 100},
    )
    rows = [full(amount="60"), full(amount=""), full(amount="many")]
    result = engine.validate(rows, contract)
    assert result["cross_skipped"] == 2
    violation = [
        v for v in result["violations"] if v["rule"] == "sum_equals"
    ][0]
    assert "amount sums to 60, expected 100" in violation["message"]
    assert (
        "2 blank or invalid amount cells were excluded"
        in violation["message"]
    )
    # The invalid cell still carries its own type violation.
    assert "type" in [v["rule"] for v in result["violations"]]


def test_sum_equals_total_column_disagreement_and_blank():
    contract = only_rule(LEDGER, LEDGER["cross_rules"][0])
    rows = [dict(r) for r in GOOD_ROWS]
    rows[1]["invoice_total"] = "300.31"
    result = engine.validate(rows, contract)
    violation = result["violations"][0]
    assert violation["column"] == "invoice_total"
    assert "must hold one total for the whole file" in violation["message"]
    assert "2 different values (300.3, 300.31)" in violation["message"]
    # Same total written two ways agrees.
    rows = [dict(r) for r in GOOD_ROWS]
    rows[0]["invoice_total"] = "300.3"
    assert engine.validate(rows, contract)["passed"]
    # No usable total: the control never ran, so it fails visibly
    # instead of looking like a pass.
    rows = [dict(r, invoice_total="") for r in GOOD_ROWS]
    result = engine.validate(rows, contract)
    assert result["passed"] is False
    assert result["cross_checks_run"] == 1
    violation = result["violations"][0]
    assert violation["column"] == "invoice_total"
    assert "blank or invalid on every row" in violation["message"]
    assert "could not be checked" in violation["message"]


def test_balance_flags_difference_and_discloses_both_sides():
    contract = only_rule(LEDGER, LEDGER["cross_rules"][1])
    rows = [
        full(debit="50", credit="40"),
        full(debit="", credit="5"),
        full(debit="10", credit="oops"),
    ]
    result = engine.validate(rows, contract)
    violation = [
        v for v in result["violations"] if v["rule"] == "balance"
    ][0]
    assert violation["row"] is None
    assert violation["column"] == "debit"
    assert "debit sums to 60, credit sums to 45" in violation["message"]
    assert "debit is 15 more than credit" in violation["message"]
    assert "1 blank or invalid debit cell was excluded" in (
        violation["message"]
    )
    assert "1 blank or invalid credit cell was excluded" in (
        violation["message"]
    )
    assert result["cross_skipped"] == 2
    rows[0]["credit"] = "50"
    rows[2]["credit"] = "5"
    result = engine.validate(rows, contract)
    assert [
        v for v in result["violations"] if v["rule"] == "balance"
    ] == []


def test_total_band_below_above_and_one_sided():
    contract = only_rule(LEDGER, LEDGER["cross_rules"][4])
    below = engine.validate([full(amount="-5")], contract)
    assert "below the expected minimum 0" in below["violations"][0]["message"]
    above = engine.validate([full(amount="600")], contract)
    assert "above the expected maximum 500" in above["violations"][0]["message"]
    assert engine.validate([full(amount="500")], contract)["passed"]
    one_sided = only_rule(
        LEDGER, {"kind": "total_band", "column": "amount", "min": 10}
    )
    assert engine.validate([full(amount="99999")], one_sided)["passed"]
    assert not engine.validate([full(amount="5")], one_sided)["passed"]


def test_row_count_band_judges_even_empty_files():
    contract = only_rule(LEDGER, LEDGER["cross_rules"][2])
    short = engine.validate([dict(GOOD_ROWS[0])], contract)
    violation = short["violations"][0]
    assert violation["row"] is None
    assert violation["column"] is None
    assert violation["rule"] == "row_count_band"
    assert "File has 1 row, below the expected minimum of 2 rows" in (
        violation["message"]
    )
    assert short["bad_rows"] == []
    assert {
        "column": None, "rule": "row_count_band",
        "severity": "error", "count": 1,
    } in short["violations_summary"]
    long = engine.validate([dict(GOOD_ROWS[0])] * 11, contract)
    assert "above the expected maximum of 10 rows" in (
        long["violations"][0]["message"]
    )
    empty = engine.validate([], contract)
    assert "row_count_band" in [v["rule"] for v in empty["violations"]]
    assert empty["cross_checks_run"] == 1


def test_group_unique_scoped_to_group():
    contract = only_rule(LEDGER, LEDGER["cross_rules"][3])
    rows = [
        full(sku="A", location="WH1"),
        full(sku="A", location="WH2"),
        full(sku="A", location="WH1"),
        full(sku="", location="WH1"),
        full(sku="B", location=""),
    ]
    result = engine.validate(rows, contract)
    assert result["cross_checks_run"] == 3
    violation = result["violations"][0]
    assert violation["row"] == 3
    assert violation["rule"] == "group_unique"
    assert "sku 'A' repeats within location 'WH1'" in violation["message"]
    assert "first appeared in row 1" in violation["message"]
    assert result["bad_rows"] == [3]


def test_missing_column_skips_aggregate_whole():
    contract = only_rule(LEDGER, LEDGER["cross_rules"][0])
    result = engine.validate([{"debit": "1"}], contract)
    assert [v["rule"] for v in result["violations"]] == [
        "missing_column"
    ] * 5
    assert result["cross_checks_run"] == 0


def test_alias_arrival_feeds_aggregate_rules():
    contract = {
        "name": "x",
        "columns": [
            col("amount", "number", aliases=["Amount Due"]),
        ],
        "cross_rules": [
            {"kind": "sum_equals", "column": "amount", "expected": 30}
        ],
    }
    rows = [{"Amount Due": "10"}, {"Amount Due": "20"}]
    assert engine.validate(rows, contract)["passed"]


def test_large_integer_sum_stays_exact():
    big = "123456789012345678901234567890"
    contract = {
        "name": "x",
        "columns": [col("amount", "integer")],
        "cross_rules": [
            {
                "kind": "total_band", "column": "amount",
                "min": 0, "max": 10 ** 15,
            }
        ],
    }
    result = engine.validate([{"amount": big}, {"amount": big}], contract)
    violation = result["violations"][0]
    assert "246913578024691357802469135780" in violation["message"]


@pytest.mark.parametrize("rules,match", [
    ([{"kind": "sum_equals", "column": "amount"}], "exactly one"),
    ([{"kind": "sum_equals", "column": "amount", "expected": 1,
       "expected_column": "invoice_total"}], "exactly one"),
    ([{"kind": "sum_equals", "column": "amount",
       "expected_column": "amount"}], "different column"),
    ([{"kind": "sum_equals", "column": "sku", "expected": 1}],
     "numeric columns"),
    ([{"kind": "sum_equals", "column": "amount", "expected": True}],
     "must be a number"),
    ([{"kind": "sum_equals", "column": "amount",
       "expected": 10 ** 16}], "must be a number"),
    ([{"kind": "balance", "left": "debit", "right": "debit"}],
     "two different"),
    ([{"kind": "balance", "left": "debit", "right": "sku"}],
     "numeric columns"),
    ([{"kind": "total_band", "column": "amount"}], "minimum, a maximum"),
    ([{"kind": "total_band", "column": "amount", "min": 5, "max": 1}],
     "above its maximum"),
    ([{"kind": "row_count_band"}], "minimum, a maximum"),
    ([{"kind": "row_count_band", "min_rows": 5, "max_rows": 1}],
     "above its maximum"),
    ([{"kind": "row_count_band", "min_rows": -1}], "whole number"),
    ([{"kind": "row_count_band", "min_rows": 1.5}], "whole number"),
    ([{"kind": "row_count_band", "min_rows": True}], "whole number"),
    ([{"kind": "row_count_band", "min_rows": 0}], "checks nothing"),
    ([{"kind": "group_unique", "column": "sku", "group_by": "sku"}],
     "two different"),
    ([{"kind": "group_unique", "column": "sku", "group_by": "nope"}],
     "unknown column"),
])
def test_validate_contract_rejects_aggregate_nonsense(rules, match):
    contract = dict(LEDGER, cross_rules=rules)
    with pytest.raises(ValueError, match=match):
        engine.validate_contract(contract)


def test_describe_aggregate_rules_plain_words():
    describe = engine.describe_cross_rule
    assert describe(LEDGER["cross_rules"][0]) == (
        "amount sums to the invoice_total total (tolerance 0.01)"
    )
    assert describe(
        {"kind": "sum_equals", "column": "amount", "expected": 1000}
    ) == "amount sums to 1,000"
    assert describe(LEDGER["cross_rules"][1]) == (
        "debit and credit sums balance"
    )
    assert describe(LEDGER["cross_rules"][2]) == (
        "row count between 2 and 10"
    )
    assert describe(LEDGER["cross_rules"][3]) == (
        "sku unique within location"
    )
    assert describe(LEDGER["cross_rules"][4]) == (
        "amount total between 0 and 500"
    )
    assert describe(
        {"kind": "total_band", "column": "amount", "min": 10}
    ) == "amount total at least 10"
    assert describe(
        {"kind": "row_count_band", "max_rows": 5}
    ) == "row count at most 5"


# ---- sanitize, diff -------------------------------------------------------


def test_sanitize_whitelists_aggregate_rules():
    names = {c["name"] for c in LEDGER["columns"]}
    rules = checker.sanitize_cross_rules(
        LEDGER["cross_rules"] + [
            {"kind": "sum_equals", "column": "nope", "expected": 1},
            {"kind": "eval", "column": "amount"},
            {"kind": "row_count_band", "min_rows": 1, "evil": "x"},
        ],
        names,
    )
    assert rules == LEDGER["cross_rules"] + [
        {"kind": "row_count_band", "min_rows": 1}
    ]
    compact = checker._compact(LEDGER)
    assert compact["cross_rules"] == LEDGER["cross_rules"]
    assert checker.sanitize_contract(compact)["cross_rules"] == (
        LEDGER["cross_rules"]
    )


def test_version_diff_reports_aggregate_rule_changes():
    before = {"name": "x", "columns": LEDGER["columns"]}
    after = dict(before, cross_rules=LEDGER["cross_rules"])
    diff = contract_diff.contract_diff(before, after)
    assert diff["cross_rules_added"] == [
        engine.describe_cross_rule(rule) for rule in LEDGER["cross_rules"]
    ]
    back = contract_diff.contract_diff(after, before)
    assert back["cross_rules_removed"] == diff["cross_rules_added"]


# ---- builder, export/import, clone, run/share -----------------------------

BUILDER_FORM = {
    "dataset_name": "ledger",
    "contract_origin": "manual",
    "template_slug": "",
    "template_variant": "full",
    "example_slug": "",
    "col_name": ["amount", "invoice_total", "debit", "credit",
                 "sku", "location"],
    "col_type": ["number", "number", "number", "number",
                 "string", "string"],
    "col_required": ["no"] * 6,
    "col_unique": ["no"] * 6,
    "col_min": [""] * 6,
    "col_max": [""] * 6,
    "col_pattern": [""] * 6,
    "col_allowed": [""] * 6,
    "col_aliases": [""] * 6,
    "col_date_format": [""] * 6,
    "rule_kind": ["sum_equals_column", "balance", "row_count_band",
                  "group_unique", "total_band", ""],
    "rule_left": ["amount", "debit", "amount", "sku", "amount",
                  "amount"],
    "rule_op": ["lte"] * 6,
    "rule_right": ["invoice_total", "credit", "invoice_total",
                   "location", "invoice_total", "invoice_total"],
    "rule_result": [""] * 6,
    "rule_tolerance": ["0.01", "", "", "", "", ""],
    "rule_relative_tolerance": [""] * 6,
    "rule_when_value": [""] * 6,
    "rule_expected": [""] * 6,
    "rule_min": ["", "", "2", "", "0", ""],
    "rule_max": ["", "", "10", "", "500", ""],
}


def test_builder_round_trip_saves_aggregate_rules(authed, db):
    resp = authed.post("/datasets/new", data=BUILDER_FORM)
    assert resp.status_code == 302
    user = store.get_user(db, "agg-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == LEDGER["cross_rules"]
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert 'value="sum_equals_column" selected' in page
    assert 'value="row_count_band" selected' in page
    assert 'value="group_unique" selected' in page
    detail = authed.get(
        f"/datasets/{dataset['id']}"
    ).get_data(as_text=True)
    assert "amount sums to the invoice_total total" in detail
    assert "sku unique within location" in detail
    assert "row count between 2 and 10" in detail


def test_builder_sum_constant_and_missing_expected(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = ["sum_equals", ""]
    form["rule_expected"] = ["1000", ""]
    form["rule_tolerance"] = ["", ""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 302
    user = store.get_user(db, "agg-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == [
        {"kind": "sum_equals", "column": "amount", "expected": 1000.0}
    ]
    form["rule_expected"] = ["", ""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "needs its expected total" in resp.get_data(as_text=True)


def test_builder_unfinished_aggregate_row_not_dropped(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = ["", "", "", "", "", ""]
    form["rule_expected"] = ["1000", "", "", "", "", ""]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "unfinished" in resp.get_data(as_text=True)
    user = store.get_user(db, "agg-user")
    assert store.list_datasets(db, user["id"]) == []


def test_export_import_and_clone_keep_aggregate_rules(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "agg-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    exported = authed.get(
        f"/datasets/{dataset['id']}/contract.json"
    ).get_data(as_text=True)
    payload = json.loads(exported)
    assert payload["contract"]["cross_rules"] == LEDGER["cross_rules"]
    resp = authed.post(
        "/datasets/import-contract", data={"contract_json": exported}
    )
    assert resp.status_code == 302
    imported = max(
        store.list_datasets(db, user["id"]), key=lambda d: d["id"]
    )
    contract = store.get_dataset(db, imported["id"])["contract"]
    assert contract["cross_rules"] == LEDGER["cross_rules"]
    clone_id = store.clone_dataset(db, dataset["id"], user["id"])
    contract = store.get_dataset(db, clone_id)["contract"]
    assert contract["cross_rules"] == LEDGER["cross_rules"]


def test_run_and_share_pages_show_file_level_violations(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "agg-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    csv_text = (
        "amount,invoice_total,debit,credit,sku,location\n"
        "100,999,50,40,A,WH1\n"
        "200,999,25,25,A,WH1\n"
    )
    resp = authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "ledger.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code in (200, 302)
    run = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    # sum_equals, balance, and group_unique fire; only the group
    # duplicate blames a row.
    assert run["errors"] == 3
    assert run["bad_rows"] == [2]
    page = authed.get(f"/runs/{run['id']}").get_data(as_text=True)
    assert "amount sums to 300, expected the invoice_total total 999" in page
    assert "sum_equals" in page
    export = authed.get(
        f"/runs/{run['id']}/export"
    ).get_data(as_text=True)
    assert "sum_equals" in export
    assert "balance" in export

    store.create_share_link(
        db, run["id"], "agg-token-123", "2999-01-01T00:00:00+00:00"
    )
    share = authed.get("/share/agg-token-123").get_data(as_text=True)
    assert "sum_equals" in share
    assert "Problems by column" in share
    assert "Whole-file checks failed" in share
    assert "not a corrected file" in share
    clean = authed.get(
        "/share/agg-token-123/clean.csv"
    ).get_data(as_text=True)
    bad = authed.get(
        "/share/agg-token-123/bad.csv"
    ).get_data(as_text=True)
    # Row 1 is clean despite the file-level errors; row 2 is bad
    # only for the group duplicate.
    assert '"100","999"' in clean
    assert '"200","999"' not in clean
    assert '"200","999"' in bad
    violations = authed.get(
        "/share/agg-token-123/violations.csv"
    ).get_data(as_text=True)
    assert "row_count_band" not in violations
    assert "sum_equals" in violations


def test_duplicate_rules_canonicalize_numbers():
    contract = dict(LEDGER, cross_rules=[
        {"kind": "sum_equals", "column": "amount", "expected": 100},
        {"kind": "sum_equals", "column": "amount", "expected": 100.0},
    ])
    with pytest.raises(ValueError, match="listed twice"):
        engine.validate_contract(contract)


def test_import_rejects_rule_with_unknown_field(authed):
    payload = {
        "name": "x",
        "columns": [
            {"name": "debit", "type": "number"},
            {"name": "credit", "type": "number"},
        ],
        "cross_rules": [
            {"kind": "balance", "left": "debit", "right": "credit",
             "relative_tolerance": 0.1},
        ],
    }
    resp = authed.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 400
    assert "does not understand" in resp.get_data(as_text=True)


def test_cross_skipped_persists_and_shows_on_run_page(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "agg-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    csv_text = (
        "amount,invoice_total,debit,credit,sku,location\n"
        "100,300,50,50,A,WH1\n"
        ",300,25,25,B,WH1\n"
        "200,300,25,25,C,WH1\n"
    )
    resp = authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "ledger.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code in (200, 302)
    run = store.get_run(db, store.list_runs(db, dataset["id"])[0]["id"])
    # The blank amount is excluded by both the sum and total-band
    # rules, counted per rule.
    assert run["cross_skipped"] == 2
    page = authed.get(f"/runs/{run['id']}").get_data(as_text=True)
    assert "excluded from whole-file sums" in page
