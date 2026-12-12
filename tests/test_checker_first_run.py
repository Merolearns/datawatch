"""Track T: checker paste option, inferred-contract disclosure with
suggested checks, and honest alerts copy (live QA findings, Dec 12)."""

import html
import io
import json
import re

import pytest

import checker
from app import create_app

DIRTY = "order_id,amount\n1,10\n2,-5\n3,\n"


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def paste(client, text, template="infer", **extra):
    return client.post(
        "/check", data={"template": template, "paste_text": text, **extra}
    )


def upload(client, content, name="data.csv", template="infer"):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return client.post(
        "/check",
        data={"template": template, "file": (io.BytesIO(content), name)},
        content_type="multipart/form-data",
    )


def hidden(body, name):
    m = re.search(rf'name="{name}" value="([^"]*)"', body)
    return html.unescape(m.group(1)) if m else None


def rerun_form(body):
    """The suggestion re-run form fields, as a browser would post them."""
    return {
        "template": "infer",
        "contract_json": hidden(body, "contract_json"),
        "filename": hidden(body, "filename"),
        "paste_text": html.unescape(
            re.search(
                r'<textarea name="paste_text" hidden>(.*?)</textarea>', body, re.S
            ).group(1)
        ),
        "apply_suggestion": re.findall(
            r'name="apply_suggestion" value="(\d+)"', body
        ),
    }


# ---- A. paste option ---------------------------------------------------------


def test_check_form_offers_paste_on_landing_check_and_template(client):
    for path in ("/", "/check", "/check/shopify-products"):
        body = client.get(path).get_data(as_text=True)
        assert 'name="paste_text"' in body, path
        assert "Or paste CSV, TSV, JSON, or NDJSON text" in body, path
        assert "not both" in body, path
        # File input must not be required, or paste-only submits block.
        assert not re.search(r'<input type="file"[^>]*required', body), path


def test_paste_csv_checks_like_upload(client):
    resp = paste(client, "order_id,amount\n1,10\n2,5\n")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "100.0/100" in body and "pasted.csv" in body
    assert "comma-delimited" in body


def test_paste_tsv_json_ndjson(client):
    resp = paste(client, "a\tb\n1\t2\n3\t4\n")
    assert resp.status_code == 200
    assert "tab-delimited" in resp.get_data(as_text=True)
    resp = paste(client, '[{"a": 1}, {"a": 2}]')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "JSON array of objects" in body and "pasted.json" in body
    resp = paste(client, '{"a": 1}\n{"a": 2}\n')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "NDJSON" in body and "pasted.ndjson" in body


def test_paste_against_template(client):
    resp = paste(client, "Title,Status\nHat,active\n", template="shopify-products")
    assert resp.status_code == 200
    assert "Shopify" in resp.get_data(as_text=True)


def test_both_file_and_paste_is_a_plain_error(client):
    resp = client.post(
        "/check",
        data={
            "template": "infer",
            "paste_text": DIRTY,
            "file": (io.BytesIO(DIRTY.encode()), "d.csv"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert "Choose a file or paste text, not both." in resp.get_data(as_text=True)


def test_neither_file_nor_paste_is_a_plain_error(client):
    for data in ({"template": "infer"}, {"template": "infer", "paste_text": "  \n"}):
        resp = client.post("/check", data=data)
        assert resp.status_code == 400
        assert "or paste CSV, TSV, JSON, or NDJSON text" in resp.get_data(
            as_text=True
        )


def test_paste_caps_match_upload_caps(client):
    too_many = "a\n" + "\n".join(str(i) for i in range(checker.MAX_ROWS + 1)) + "\n"
    resp = paste(client, too_many)
    assert resp.status_code == 400
    assert f"up to {checker.MAX_ROWS} data rows" in resp.get_data(as_text=True)
    wide = ",".join(f"c{i}" for i in range(checker.MAX_COLUMNS + 1)) + "\n1\n"
    resp = paste(client, wide)
    assert resp.status_code == 400
    assert f"up to {checker.MAX_COLUMNS} columns" in resp.get_data(as_text=True)


def test_paste_oversize_text_refused():
    with pytest.raises(checker.CheckError, match="Pasted text can have up to"):
        checker.read_paste("a\n" + "1\n" * (checker.MAX_TEXT_CHARS // 2 + 1))


def test_paste_counts_against_the_same_rate_limit(client, app):
    app.config["CHECKER_RATE_LIMIT"] = 2
    assert paste(client, "a\n1\n").status_code == 200
    assert paste(client, "a\n1\n").status_code == 200
    assert paste(client, "a\n1\n").status_code == 429


def test_paste_result_is_no_store(client):
    resp = paste(client, "a\n1\n")
    assert resp.headers.get("Cache-Control") == "no-store"


# ---- B. inferred disclosure and suggested checks -----------------------------


def test_dirty_demo_discloses_inference_and_suggests_checks(client):
    resp = paste(client, DIRTY)
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    # Inference still passes the file; the disclosure explains why and
    # the suggestions name the checks that would catch the dirt.
    assert "100.0/100" in body
    assert "This contract was inferred from this file alone" in body
    assert "Require amount on every row" in body
    assert "2 of 3 rows have a value; 1 is blank." in body
    assert "Require amount to be at least 0" in body
    assert "1 of 2 values is negative." in body
    assert "Re-run with suggested checks" in body
    assert "heuristics" in body


def test_upload_result_also_suggests_checks(client):
    body = upload(client, DIRTY, name="orders.csv").get_data(as_text=True)
    assert "Require amount to be at least 0" in body
    assert hidden(body, "filename") == "orders.csv"


def test_rerun_applies_suggestions_and_flags_the_dirt(client):
    body = paste(client, DIRTY).get_data(as_text=True)
    resp = client.post("/check", data=rerun_form(body))
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "87.5/100" in body and "Fail" in body
    assert "You applied these suggested checks" in body
    assert "Require amount on every row; Require amount to be at least 0" in body
    # Applied rules leave the suggestion list; nothing stricter remains.
    assert "No stricter checks are suggested" in body
    # The save-as-contract form carries the applied rules.
    saved = json.loads(hidden(body, "contract"))
    amount = next(c for c in saved["columns"] if c["name"] == "amount")
    assert amount["required"] is True and amount["min"] == 0


def test_rerun_can_apply_only_one_suggestion(client):
    body = paste(client, DIRTY).get_data(as_text=True)
    form = rerun_form(body)
    form["apply_suggestion"] = ["1"]  # minimum only
    body = client.post("/check", data=form).get_data(as_text=True)
    assert "Fail" in body
    assert "Require amount on every row" in body  # still suggested
    saved = json.loads(hidden(body, "contract"))
    amount = next(c for c in saved["columns"] if c["name"] == "amount")
    assert amount["min"] == 0 and not amount.get("required")


def test_clean_inferred_file_discloses_without_suggestions(client):
    body = paste(client, "order_id,amount\n1,10\n2,5\n").get_data(as_text=True)
    assert "This contract was inferred from this file alone" in body
    assert "No stricter checks are suggested" in body
    assert "Re-run with suggested checks" not in body


def test_template_result_has_no_inference_disclosure(client):
    body = paste(
        client, "Title,Status\nHat,active\n", template="shopify-products"
    ).get_data(as_text=True)
    assert "inferred from this file alone" not in body
    assert "Suggested stricter checks" not in body


def test_suggest_checks_matrix():
    header = ["order_id", "amount", "note", "rare"]
    rows = [
        ["1", "10", "x", ""],
        ["1", "-2", "", ""],
        ["2", "3", "y", "z"],
        ["3", "", "", ""],
    ]
    contract = checker.infer_contract("t", header, rows)
    got = [(s["column"], s["rule"]) for s in checker.suggest_checks(header, rows, contract)]
    # order_id duplicates suggest unique; amount blanks (3 of 4 filled)
    # and a negative suggest required + minimum; note is half blank, so
    # no required suggestion; rare is mostly blank, no suggestion.
    assert got == [
        ("order_id", "unique"),
        ("amount", "required"),
        ("amount", "min"),
    ]


def test_identity_column_matches_tokens_not_substrings():
    for name in ("order_id", "customer email", "sku", "promo-code", "id"):
        assert checker._identity_column(name), name
    for name in ("valid", "paid", "grid", "amount", "identity"):
        assert not checker._identity_column(name), name


def test_suggest_checks_skips_rules_already_set():
    header = ["amount"]
    rows = [["-1"], [""]]
    contract = {
        "name": "t",
        "columns": [checker._col("amount", "integer", required=True, min=0)],
    }
    assert checker.suggest_checks(header, rows, contract) == []


def test_apply_suggestions_ignores_bad_indexes():
    rows = [["-1"], ["2"], [""]]
    contract = checker.infer_contract("t", ["amount"], rows)
    suggestions = checker.suggest_checks(["amount"], rows, contract)
    assert [s["rule"] for s in suggestions] == ["required", "min"]
    applied, labels = checker.apply_suggestions(contract, suggestions, [99, -1])
    assert labels == []
    assert applied["columns"][0]["min"] is None
    # Original contract is not mutated.
    applied, labels = checker.apply_suggestions(contract, suggestions, [0, 1])
    assert contract["columns"][0]["required"] is False
    assert applied["columns"][0]["required"] is True


def test_rerun_with_unreadable_contract_is_a_plain_error(client):
    resp = paste(client, DIRTY, contract_json="{not json")
    assert resp.status_code == 400
    assert "That contract could not be read" in resp.get_data(as_text=True)


def test_rerun_contract_is_sanitized(client):
    evil = json.dumps(
        {
            "name": "x",
            "columns": [
                {
                    "name": "amount",
                    "type": "integer",
                    "required": True,
                    "pattern": "(a+)+$",
                    "aliases": ["amt"],
                }
            ],
        }
    )
    resp = paste(client, "amount\n5\n", contract_json=evil)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "(a+)+$" not in body and "aliases" not in body


def test_compact_keeps_zero_minimum():
    contract = {
        "name": "t",
        "columns": [checker._col("amount", "integer", min=0)],
    }
    compact = checker._compact(contract)
    assert compact["columns"][0]["min"] == 0
    assert "required" not in compact["columns"][0]


def test_rerun_round_trip_preserves_delimiter_like_values(client):
    # Values full of semicolons and tabs: the serialized re-run CSV
    # must re-parse with the comma dialect, not split on them.
    text = 'note,amount\n"a;b;c;d;e",1\n"f\tg",\n"h;i",3\n'
    body = paste(client, text).get_data(as_text=True)
    assert "Require amount on every row" in body
    form = rerun_form(body)
    resp = client.post("/check", data=form)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Rows checked: 3" in body
    payload = json.loads(
        re.search(
            r'<script type="application/json" id="check-payload">(.*?)</script>',
            body,
            re.S,
        ).group(1)
    )
    assert payload["header"] == ["note", "amount"]
    assert payload["rows"][0] == ["a;b;c;d;e", "1"]
    assert payload["rows"][1] == ["f\tg", ""]


def test_rerun_form_escapes_textarea_breakout(client):
    text = 'note,amount\n"</textarea><script>alert(1)</script>",1\n"x",\n"y",3\n'
    body = paste(client, text).get_data(as_text=True)
    assert "</textarea><script>alert(1)" not in body
    assert "&lt;/textarea&gt;" in body


# ---- C. honest alerts copy ----------------------------------------------------


def test_landing_alerts_copy_is_webhook_specific(client):
    body = " ".join(client.get("/").get_data(as_text=True).split())
    assert "webhook alerts" in body
    assert "Email alerts are built but sending is not enabled yet" in body
    assert "fix-list links, and alerts" not in body
