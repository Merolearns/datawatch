"""Track W: cross-field rules between columns of one row.

Date order, numeric compare, product-equals-total, and required-if,
edited in the builder, carried by export/import, version diffs,
clones, and checker saves. Blank or type-invalid operands are judged
by the column rules only, never double-flagged.
"""

import json

import pytest

import checker
import contract_diff
import engine
import examples
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "cross.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "cross-user", "password": "password123"},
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


INVOICE = {
    "name": "invoices",
    "columns": [
        col("issue_date", "date", required=True),
        col("due_date", "date", required=True),
        col("quantity", "integer", required=True),
        col("unit_price", "number", required=True),
        col("line_total", "number", required=True),
        col("status", allowed=["sent", "paid"]),
        col("paid_at", "date"),
    ],
    "cross_rules": [
        {"kind": "date_order", "left": "issue_date", "right": "due_date"},
        {
            "kind": "product",
            "left": "quantity",
            "right": "unit_price",
            "result": "line_total",
            "tolerance": 0.01,
        },
        {
            "kind": "required_if",
            "when_column": "status",
            "when_value": "paid",
            "column": "paid_at",
        },
    ],
}

GOOD = {
    "issue_date": "2026-11-01",
    "due_date": "2026-12-01",
    "quantity": "3",
    "unit_price": "0.10",
    "line_total": "0.30",
    "status": "paid",
    "paid_at": "2026-11-20",
}


def rules_of(result):
    return [v["rule"] for v in result["violations"]]


# ---- engine evaluation ----------------------------------------------------


def test_clean_row_passes_with_cross_checks_counted():
    result = engine.validate([dict(GOOD)], INVOICE)
    assert result["passed"] and result["violations"] == []
    plain = engine.validate(
        [dict(GOOD)], {k: v for k, v in INVOICE.items() if k != "cross_rules"}
    )
    assert result["checks_run"] == plain["checks_run"] + 3


def test_date_order_flags_due_before_issue():
    row = dict(GOOD, due_date="2026-10-01")
    result = engine.validate([row], INVOICE)
    assert rules_of(result) == ["date_order"]
    violation = result["violations"][0]
    assert violation["column"] == "due_date"
    assert "due_date 2026-10-01 is before issue_date 2026-11-01" in (
        violation["message"]
    )
    assert result["bad_rows"] == [1]
    assert result["column_stats"]["due_date"]["violations"] == 1
    assert result["cross_checks_run"] == 3
    assert result["cross_errors"] == 1


def test_date_order_same_day_passes_and_slash_dates_use_column_format():
    contract = {
        "name": "x",
        "columns": [
            col("start", "date", required=True, date_format="mdy"),
            col("end", "date", required=True, date_format="mdy"),
        ],
        "cross_rules": [
            {"kind": "date_order", "left": "start", "right": "end"}
        ],
    }
    same = engine.validate(
        [{"start": "11/01/2026", "end": "11/01/2026"}], contract
    )
    assert same["passed"]
    early = engine.validate(
        [{"start": "11/02/2026", "end": "11/01/2026"}], contract
    )
    assert rules_of(early) == ["date_order"]


def test_compare_ops_and_tolerance_edges():
    contract = {
        "name": "ads",
        "columns": [
            col("impressions", "integer", required=True),
            col("clicks", "integer", required=True),
            col("conversions", "integer", required=True),
        ],
        "cross_rules": [
            {"kind": "compare", "left": "clicks", "op": "lte",
             "right": "impressions"},
            {"kind": "compare", "left": "conversions", "op": "lte",
             "right": "clicks", "tolerance": 2},
            {"kind": "compare", "left": "clicks", "op": "gte",
             "right": "conversions"},
        ],
    }
    ok = engine.validate(
        [{"impressions": "100", "clicks": "100", "conversions": "102"}],
        contract,
    )
    # conversions 102 within tolerance 2 of clicks 100; clicks >=
    # conversions fails without tolerance on that rule.
    assert rules_of(ok) == ["compare"]
    bad = engine.validate(
        [{"impressions": "90", "clicks": "100", "conversions": "5"}],
        contract,
    )
    assert rules_of(bad) == ["compare"]
    assert "clicks 100 is more than impressions 90" in (
        bad["violations"][0]["message"]
    )


def test_compare_eq_with_tolerance():
    contract = {
        "name": "x",
        "columns": [col("a", "number", required=True),
                    col("b", "number", required=True)],
        "cross_rules": [
            {"kind": "compare", "left": "a", "op": "eq", "right": "b",
             "tolerance": 0.5}
        ],
    }
    assert engine.validate([{"a": "10", "b": "10.5"}], contract)["passed"]
    result = engine.validate([{"a": "10", "b": "10.51"}], contract)
    assert rules_of(result) == ["compare"]
    assert "not equal to" in result["violations"][0]["message"]


def test_product_exact_decimal_and_tolerances():
    # 3 x 0.10 is exactly 0.30 in decimal; no tolerance needed.
    exact = dict(INVOICE)
    exact["cross_rules"] = [
        {"kind": "product", "left": "quantity", "right": "unit_price",
         "result": "line_total"}
    ]
    assert engine.validate([dict(GOOD)], exact)["passed"]
    off = engine.validate([dict(GOOD, line_total="0.31")], exact)
    assert rules_of(off) == ["product"]
    assert "quantity 3 x unit_price 0.10 is 0.3, not line_total 0.31" in (
        off["violations"][0]["message"]
    )
    # Absolute tolerance edge: 0.01 covers 0.31, not 0.32.
    assert engine.validate([dict(GOOD, line_total="0.31")], INVOICE)["passed"]
    assert rules_of(
        engine.validate([dict(GOOD, line_total="0.32")], INVOICE)
    ) == ["product"]
    # Relative tolerance scales with the expected total.
    relative = dict(INVOICE)
    relative["cross_rules"] = [
        {"kind": "product", "left": "quantity", "right": "unit_price",
         "result": "line_total", "relative_tolerance": 0.01}
    ]
    big = dict(GOOD, quantity="1000", unit_price="10.00",
               line_total="10050.00")
    assert engine.validate([big], relative)["passed"]
    assert rules_of(
        engine.validate([dict(big, line_total="10150.00")], relative)
    ) == ["product"]


def test_product_large_integers_stay_exact():
    # Beyond the default 28-digit Decimal context: rounding here
    # would invent or hide a violation.
    contract = {
        "name": "x",
        "columns": [col("a", "integer", required=True),
                    col("b", "integer", required=True),
                    col("t", "integer", required=True)],
        "cross_rules": [
            {"kind": "product", "left": "a", "right": "b", "result": "t"}
        ],
    }
    big = "123456789012345678901234567890"
    exact = str(int(big) * 2)
    assert engine.validate(
        [{"a": big, "b": "2", "t": exact}], contract
    )["passed"]
    off_by_one = engine.validate(
        [{"a": big, "b": "2", "t": str(int(exact) + 1)}], contract
    )
    assert rules_of(off_by_one) == ["product"]


def test_required_if_trigger_blank_and_other_value():
    missing = engine.validate([dict(GOOD, paid_at="")], INVOICE)
    assert rules_of(missing) == ["required_if"]
    assert missing["violations"][0]["column"] == "paid_at"
    sent = engine.validate(
        [dict(GOOD, status="sent", paid_at="")], INVOICE
    )
    assert sent["passed"]
    # Exact match: a different case does not trigger (and the allowed
    # list flags it instead).
    cased = engine.validate(
        [dict(GOOD, status="Paid", paid_at="")], INVOICE
    )
    assert rules_of(cased) == ["allowed"]


def test_blank_and_invalid_operands_not_double_flagged():
    rows = [
        # Blank due date: required only, no date_order.
        dict(GOOD, due_date=""),
        # Type-invalid quantity: type only, no product.
        dict(GOOD, quantity="many"),
        # Ambiguous slash date: type only, no date_order.
        dict(GOOD, due_date="12/01/2026"),
        # Blank optional trigger: required_if stays silent.
        dict(GOOD, status="", paid_at=""),
    ]
    result = engine.validate(rows, INVOICE)
    assert rules_of(result) == ["required", "type", "type"]
    assert result["bad_rows"] == [1, 2, 3]


def test_missing_column_skips_rule_whole():
    rows = [{k: v for k, v in GOOD.items() if k != "due_date"}]
    result = engine.validate(rows, INVOICE)
    assert rules_of(result) == ["missing_column"]


def test_alias_arrival_feeds_cross_rules():
    contract = {
        "name": "x",
        "columns": [
            col("issue_date", "date", required=True),
            col("due_date", "date", required=True,
                aliases=["Due Date"]),
        ],
        "cross_rules": [
            {"kind": "date_order", "left": "issue_date",
             "right": "due_date"}
        ],
    }
    result = engine.validate(
        [{"issue_date": "2026-11-05", "Due Date": "2026-11-01"}], contract
    )
    assert rules_of(result) == ["date_order"]
    assert result["column_sources"] == {"due_date": "Due Date"}


def test_score_and_summary_include_cross_violations():
    rows = [dict(GOOD), dict(GOOD, due_date="2026-10-01")]
    result = engine.validate(rows, INVOICE)
    assert result["summary"]["errors"] == 1
    assert result["violations_summary"] == [
        {"column": "due_date", "rule": "date_order", "severity": "error", "count": 1}
    ]
    assert 0 < result["score"] < 100


# ---- contract validation ---------------------------------------------------


@pytest.mark.parametrize("rules,match", [
    ([{"kind": "nope", "left": "a", "right": "b"}], "kind"),
    ([{"kind": "compare", "left": "a", "op": "lt", "right": "b"}], "op"),
    ([{"kind": "compare", "left": "a", "op": "lte", "right": "ghost"}],
     "unknown column"),
    ([{"kind": "compare", "left": "a", "op": "lte", "right": "a"}],
     "two different"),
    ([{"kind": "date_order", "left": "a", "right": "b"}], "date columns"),
    ([{"kind": "product", "left": "a", "right": "b", "result": "a"}],
     "different column"),
    ([{"kind": "compare", "left": "n", "op": "lte", "right": "m",
       "tolerance": -1}], "tolerance"),
    ([{"kind": "compare", "left": "n", "op": "lte", "right": "m",
       "tolerance": True}], "tolerance"),
    ([{"kind": "product", "left": "n", "right": "m", "result": "t",
       "relative_tolerance": 2}], "relative_tolerance"),
    ([{"kind": "required_if", "when_column": "s", "when_value": "",
       "column": "a"}], "trigger value"),
    ([{"kind": "required_if", "when_column": "s", "when_value": "x",
       "column": "s"}], "two different"),
    ("not-a-list", "up to"),
    ([{"kind": "compare", "left": "n", "op": "lte", "right": "m"}] * 2,
     "listed twice"),
])
def test_validate_contract_rejects_nonsense(rules, match):
    contract = {
        "name": "x",
        "columns": [
            col("a"), col("b"), col("s"),
            col("n", "number"), col("m", "number"), col("t", "number"),
        ],
        "cross_rules": rules,
    }
    with pytest.raises(ValueError, match=match):
        engine.validate_contract(contract)


def test_validate_contract_rule_cap():
    contract = {
        "name": "x",
        "columns": [col("n", "number"), col("m", "number")],
        "cross_rules": [
            {"kind": "compare", "left": "n", "op": "lte", "right": "m",
             "tolerance": i}
            for i in range(engine.MAX_CROSS_RULES + 1)
        ],
    }
    with pytest.raises(ValueError, match="cross-field rules"):
        engine.validate_contract(contract)


def test_describe_cross_rule_plain_words():
    assert engine.describe_cross_rule(INVOICE["cross_rules"][0]) == (
        "issue_date on or before due_date"
    )
    assert engine.describe_cross_rule(
        {"kind": "compare", "left": "clicks", "op": "lte",
         "right": "impressions"}
    ) == "clicks at most impressions"
    assert "quantity x unit_price equals line_total" in (
        engine.describe_cross_rule(INVOICE["cross_rules"][1])
    )
    assert engine.describe_cross_rule(INVOICE["cross_rules"][2]) == (
        "paid_at required when status is 'paid'"
    )


# ---- checker, examples, sanitize -------------------------------------------


def test_examples_carry_obvious_rules_and_samples_flag_them():
    invoice = examples.EXAMPLES["invoice-register"]
    assert invoice["cross_rules"] == [
        {"kind": "date_order", "left": "issue_date", "right": "due_date"}
    ]
    ads = examples.EXAMPLES["ad-spend-export"]
    assert ads["cross_rules"][0]["kind"] == "compare"
    for slug in ("invoice-register", "ad-spend-export"):
        ex = examples.EXAMPLES[slug]
        header, rows, _ = checker.read_csv(ex["sample"].encode())
        _, result, _ = checker.run_check(slug, "sample.csv", header, rows)
        assert result["summary"]["errors"] == ex["planted_errors"]
        kinds = {v["rule"] for v in result["violations"]}
        assert kinds & {"date_order", "compare"}


def test_example_contract_and_save_keep_rules(authed, db):
    contract = checker.example_contract("invoice-register")
    assert contract["cross_rules"]
    resp = authed.post(
        "/check/save",
        data={"contract": "{}", "template": "invoice-register"},
    )
    assert resp.status_code == 302
    user = store.get_user(db, "cross-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == contract["cross_rules"]


def test_checker_rule_skipped_when_column_absent():
    # clicks/impressions are optional in the example; a file without
    # them checks clean of the compare rule and says what was skipped.
    csv_text = (
        "date,campaign,channel,spend\n"
        "2026-11-01,Winter sale,search,10.00\n"
    )
    header, rows, _ = checker.read_csv(csv_text.encode())
    contract, result, info = checker.run_check(
        "ad-spend-export", "ads.csv", header, rows
    )
    assert "cross_rules" not in contract
    assert result["passed"]
    assert any("not checked" in line for line in info)


def test_sanitize_whitelists_rules_and_drops_nonsense():
    raw = {
        "name": "x",
        "columns": [
            {"name": "clicks", "type": "integer"},
            {"name": "impressions", "type": "integer"},
        ],
        "cross_rules": [
            {"kind": "compare", "left": "clicks", "op": "lte",
             "right": "impressions", "evil": "key"},
            {"kind": "compare", "left": "clicks", "op": "lte",
             "right": "ghost"},
            {"kind": "eval", "left": "clicks"},
            "junk",
        ],
    }
    contract = checker.sanitize_contract(raw)
    assert contract["cross_rules"] == [
        {"kind": "compare", "left": "clicks", "op": "lte",
         "right": "impressions"}
    ]
    # A rule that survives whitelisting but is nonsense (bad op)
    # rejects the whole untrusted contract, like inverted ranges.
    raw["cross_rules"] = [
        {"kind": "compare", "left": "clicks", "op": "lt",
         "right": "impressions"}
    ]
    assert checker.sanitize_contract(raw) is None


def test_compact_keeps_rules_for_pending_save():
    compact = checker._compact(INVOICE)
    assert compact["cross_rules"] == INVOICE["cross_rules"]
    assert checker.sanitize_contract(compact)["cross_rules"] == (
        INVOICE["cross_rules"]
    )


# ---- builder, export/import, diff, clone ------------------------------------

BUILDER_FORM = {
    "dataset_name": "invoices",
    "contract_origin": "manual",
    "template_slug": "",
    "template_variant": "full",
    "example_slug": "",
    "col_name": ["issue_date", "due_date", "quantity", "unit_price",
                 "line_total", "status", "paid_at"],
    "col_type": ["date", "date", "integer", "number", "number",
                 "string", "date"],
    "col_required": ["yes", "yes", "yes", "yes", "yes", "no", "no"],
    "col_unique": ["no"] * 7,
    "col_min": [""] * 7,
    "col_max": [""] * 7,
    "col_pattern": [""] * 7,
    "col_allowed": ["", "", "", "", "", "sent, paid", ""],
    "col_aliases": [""] * 7,
    "col_date_format": [""] * 7,
    "rule_kind": ["date_order", "product", "required_if", ""],
    "rule_left": ["issue_date", "quantity", "status", "issue_date"],
    "rule_op": ["lte", "lte", "lte", "lte"],
    "rule_right": ["due_date", "unit_price", "paid_at", "due_date"],
    "rule_result": ["", "line_total", "", ""],
    "rule_tolerance": ["", "0.01", "", ""],
    "rule_relative_tolerance": ["", "", "", ""],
    "rule_when_value": ["", "", "paid", ""],
}


def test_builder_round_trip_saves_rules(authed, db):
    resp = authed.post("/datasets/new", data=BUILDER_FORM)
    assert resp.status_code == 302
    user = store.get_user(db, "cross-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert saved["cross_rules"] == INVOICE["cross_rules"]
    # Edit page prefills the rules for review.
    page = authed.get(
        f"/datasets/{dataset['id']}/edit"
    ).get_data(as_text=True)
    assert "Cross-field rules" in page
    assert 'value="date_order" selected' in page
    assert 'value="paid"' in page
    # Dataset page lists them in plain words.
    detail = authed.get(
        f"/datasets/{dataset['id']}"
    ).get_data(as_text=True)
    assert "issue_date on or before due_date" in detail
    assert "paid_at required when status is" in detail


def test_builder_rejects_rule_for_renamed_column(authed):
    form = dict(BUILDER_FORM)
    form["rule_right"] = ["due", "unit_price", "paid_at", "due_date"]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "unknown column" in resp.get_data(as_text=True)


def test_builder_example_draft_prefills_rules(authed):
    page = authed.get(
        "/datasets/new?example=invoice-register"
    ).get_data(as_text=True)
    assert 'value="date_order" selected' in page
    assert 'value="issue_date" selected' in page
    assert 'value="due_date" selected' in page


def test_export_import_round_trip_keeps_rules(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "cross-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    exported = authed.get(
        f"/datasets/{dataset['id']}/contract.json"
    ).get_data(as_text=True)
    payload = json.loads(exported)
    assert payload["contract"]["cross_rules"] == INVOICE["cross_rules"]
    resp = authed.post(
        "/datasets/import-contract", data={"contract_json": exported}
    )
    assert resp.status_code == 302
    imported = max(
        store.list_datasets(db, user["id"]), key=lambda d: d["id"]
    )
    assert imported["id"] != dataset["id"]
    contract = store.get_dataset(db, imported["id"])["contract"]
    assert contract["cross_rules"] == INVOICE["cross_rules"]


def test_rule_free_export_shape_unchanged(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = [""]
    authed.post("/datasets/new", data=form)
    user = store.get_user(db, "cross-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    payload = json.loads(
        authed.get(
            f"/datasets/{dataset['id']}/contract.json"
        ).get_data(as_text=True)
    )
    assert "cross_rules" not in payload["contract"]
    saved = store.get_dataset(db, dataset["id"])["contract"]
    assert "cross_rules" not in saved


def test_version_diff_reports_rule_changes():
    before = {"name": "x", "columns": INVOICE["columns"]}
    after = dict(before, cross_rules=INVOICE["cross_rules"][:1])
    diff = contract_diff.contract_diff(before, after)
    assert diff["cross_rules_added"] == [
        "issue_date on or before due_date"
    ]
    assert diff["cross_rules_removed"] == []
    back = contract_diff.contract_diff(after, before)
    assert back["cross_rules_removed"] == [
        "issue_date on or before due_date"
    ]
    same = contract_diff.contract_diff(after, after)
    assert same["cross_rules_added"] == []
    assert same["cross_rules_removed"] == []


def test_clone_keeps_rules(authed, db):
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "cross-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    clone_id = store.clone_dataset(db, dataset["id"], user["id"])
    contract = store.get_dataset(db, clone_id)["contract"]
    assert contract["cross_rules"] == INVOICE["cross_rules"]


def test_run_and_share_pages_show_cross_violations(authed, db):
    # End to end through a real run: upload, run page, violations
    # export, and the clean/bad split all carry the cross violation.
    authed.post("/datasets/new", data=BUILDER_FORM)
    user = store.get_user(db, "cross-user")
    dataset = store.list_datasets(db, user["id"])[-1]
    csv_text = (
        "issue_date,due_date,quantity,unit_price,line_total,status,paid_at\n"
        "2026-11-05,2026-11-01,3,0.10,0.30,sent,\n"
        "2026-11-05,2026-12-05,3,0.10,0.30,sent,\n"
    )
    import io

    resp = authed.post(
        f"/datasets/{dataset['id']}/run",
        data={"csv_file": (io.BytesIO(csv_text.encode()), "invoices.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code in (200, 302)
    runs = store.list_runs(db, dataset["id"])
    assert runs and runs[0]["errors"] == 1
    run = store.get_run(db, runs[0]["id"])
    assert run["bad_rows"] == [1]
    assert run["violations"][0]["rule"] == "date_order"
    export = authed.get(
        f"/runs/{run['id']}/export"
    ).get_data(as_text=True)
    assert "date_order" in export


def test_builder_unfinished_rule_row_not_dropped_quietly(authed, db):
    form = dict(BUILDER_FORM)
    form["rule_kind"] = ["date_order", "product", "required_if", ""]
    form["rule_tolerance"] = ["", "0.01", "", "0.5"]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    assert "unfinished" in resp.get_data(as_text=True)
    user = store.get_user(db, "cross-user")
    assert store.list_datasets(db, user["id"]) == []


def test_import_rejects_unrecognized_or_over_cap_rules(authed):
    payload = {
        "name": "x",
        "columns": [
            {"name": "clicks", "type": "integer"},
            {"name": "impressions", "type": "integer"},
        ],
        "cross_rules": [
            {"kind": "compare", "left": "clicks", "op": "lte",
             "right": "impressions"},
            {"kind": "eval", "left": "clicks"},
        ],
    }
    resp = authed.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 400
    assert "could not be imported" in resp.get_data(as_text=True)


def test_required_if_dead_trigger_rejected():
    contract = {
        "name": "x",
        "columns": [
            col("status", allowed=["sent", "paid"]),
            col("paid_at", "date"),
        ],
        "cross_rules": [
            {"kind": "required_if", "when_column": "status",
             "when_value": "Paid", "column": "paid_at"}
        ],
    }
    with pytest.raises(ValueError, match="could never fire"):
        engine.validate_contract(contract)
