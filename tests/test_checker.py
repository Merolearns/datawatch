import csv
import datetime
import hashlib
import html
import io
import json
import re
import shutil
import sqlite3
import subprocess
import zipfile

import openpyxl
import pytest

import checker
import checker_parsing
import store
from app import create_app


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def check(client, content, name="data.csv", template="infer"):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return client.post(
        "/check",
        data={"template": template, "file": (io.BytesIO(content), name)},
        content_type="multipart/form-data",
    )


def payload(resp):
    m = re.search(
        rb'<script type="application/json" id="check-payload">(.*?)</script>',
        resp.data,
        re.S,
    )
    return json.loads(m.group(1))


def rules(resp):
    return [v[2] for v in payload(resp)["violations"]]


def test_landing_renders_logged_out(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Free during beta. Planned pricing." in body
    assert "$29" in body and "$79" in body
    assert 'action="/check"' in body and 'name="file"' in body
    assert "row-level fix list" in body
    assert '<link rel="canonical"' in body and 'name="description"' in body


def test_logged_in_root_is_dashboard(client):
    client.post("/register", data={"username": "dash", "password": "password123"})
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Your datasets" in resp.data


def test_csv_check_end_to_end(client):
    csv_text = "order_id,email,amount\n1,a@x.com,10\n2,b@x.com,5\n3,c@x.com,7\n"
    resp = check(client, csv_text)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "100.0/100" in body and "Pass" in body
    assert "integer" in body and "email" in body  # inferred contract shown
    data = payload(resp)
    assert data["header"] == ["order_id", "email", "amount"]
    assert len(data["rows"]) == 3 and data["bad"] == []


def test_template_violations_split_clean_and_bad_rows(client):
    csv_text = (
        "Email,Lifecycle stage\n"
        "a@x.com,Lead\n"
        "a@x.com,Customer\n"
        "c@x.com,Prospect\n"
        "d@x.com,Customer\n"
    )
    resp = check(client, csv_text, template="hubspot-contacts")
    assert resp.status_code == 200
    assert b"Fail" in resp.data
    assert sorted(rules(resp)) == ["allowed", "unique"]
    data = payload(resp)
    assert data["bad"] == [2, 3]
    clean = [r for i, r in enumerate(data["rows"], 1) if i not in data["bad"]]
    assert [r[0] for r in clean] == ["a@x.com", "d@x.com"]


def test_semicolon_and_cp1252_detection(client):
    content = "name;city\nRené;Zürich\nAna;Lisboa\n".encode("cp1252")
    resp = check(client, content)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Windows-1252" in body and "semicolon" in body
    assert payload(resp)["rows"][0] == ["René", "Zürich"]


def _xlsx_bytes(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_check_end_to_end(client):
    content = _xlsx_bytes(
        [
            ["Journal No.", "Journal Date", "Account Name", "Debits", "Credits"],
            [1, datetime.datetime(2026, 1, 5), "Cash", 100.0, None],
            [1, datetime.datetime(2026, 1, 5), "Sales", None, 100.0],
        ]
    )
    resp = check(client, content, name="j.xlsx", template="quickbooks-journal")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "first sheet only" in body and "Pass" in body
    assert payload(resp)["rows"][0] == ["1", "2026-01-05", "Cash", "100", ""]


@pytest.mark.parametrize(
    "slug,title",
    [
        ("shopify-products", "Shopify product import"),
        ("hubspot-contacts", "HubSpot contacts import"),
        ("quickbooks-journal", "QuickBooks Online journal import"),
        ("salesforce-contacts", "Salesforce contacts import"),
        ("salesforce-leads", "Salesforce leads import"),
        ("mailchimp-audience", "Mailchimp audience import"),
        ("woocommerce-products", "WooCommerce product import"),
        ("xero-manual-journals", "Xero manual journal import"),
        ("quickbooks-customers", "QuickBooks Online customers import"),
        ("quickbooks-vendors", "QuickBooks Online vendors import"),
        ("netsuite-journal", "NetSuite journal entry import"),
        ("klaviyo-list", "Klaviyo list import"),
        ("square-items", "Square item library import"),
        ("gusto-team-members", "Gusto team member import"),
    ],
)
def test_template_pages_render(client, slug, title):
    resp = client.get(f"/check/{slug}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert title in body.split("</title>")[0]
    assert 'name="description"' in body
    assert f'href="https://localhost/check/{slug}"' in body
    assert f'name="template" value="{slug}"' in body


def test_unknown_template_page_404(client):
    assert client.get("/check/nope").status_code == 404


def test_shopify_variant_row_rule(client):
    csv_text = (
        "Title,URL handle,Price,Status\n"
        "Shirt,shirt,10,active\n"
        ",shirt,12,active\n"
        ",,12,active\n"
        "Hat,bad handle,-1,live\n"
    )
    resp = check(client, csv_text, template="shopify-products")
    found = {(v[0], v[2]) for v in payload(resp)["violations"]}
    assert (3, "shopify_title") in found
    assert (2, "shopify_title") not in found
    assert {(4, "pattern"), (4, "range"), (4, "allowed")} <= found


def test_shopify_blank_status_only_when_column_present(client):
    resp = check(
        client, "Title,Status\nShirt,\nHat,draft\n", template="shopify-products"
    )
    found = {(v[0], v[1], v[2]) for v in payload(resp)["violations"]}
    assert found == {(1, "Status", "required")}
    resp = check(client, "Title\nShirt\n", template="shopify-products")
    assert payload(resp)["violations"] == []


def test_hubspot_missing_email_column(client):
    resp = check(client, "First name\nAna\n", template="hubspot-contacts")
    assert "missing_column" in rules(resp)
    assert b"Contract columns not in this file, so not checked" in resp.data


def test_quickbooks_rules(client):
    csv_text = (
        "journal no.,Journal Date,Account Name,Debits,Credits,Name\n"
        "1,2026-01-05,Cash,100,,\n"
        "1,2026-01-05,Sales,,90,\n"
        "2,13/45/2026,Accounts Payable,50,,\n"
        "2,01/05/2026,Cash,,50,\n"
    )
    resp = check(client, csv_text, template="quickbooks-journal")
    found = {(v[0], v[1], v[2]) for v in payload(resp)["violations"]}
    assert (1, "Journal No.", "journal_balance") in found
    assert (3, "Journal Date", "journal_date") in found
    assert (3, "Name", "journal_name") in found
    assert not any(r == "journal_balance" and row == 3 for row, _, r in found)
    assert b"Fail" in resp.data


def test_quickbooks_line_rule():
    import checker

    out, _ = checker._journal_checks(
        [
            {"Debits": "5", "Credits": "5"},
            {"Debits": "", "Credits": ""},
            {"Debits": "0", "Credits": ""},
            {"Debits": "5", "Credits": ""},
        ]
    )
    assert [v["row"] for v in out if v["rule"] == "journal_line"] == [1, 2, 3]


NEW_TEMPLATE_SLUGS = [
    "salesforce-contacts",
    "salesforce-leads",
    "mailchimp-audience",
    "woocommerce-products",
    "xero-manual-journals",
    "quickbooks-customers",
    "quickbooks-vendors",
    "netsuite-journal",
    "klaviyo-list",
    "square-items",
    "gusto-team-members",
]


def found_rules(resp):
    return {(v[0], v[1], v[2]) for v in payload(resp)["violations"]}


def test_salesforce_contacts_rules(client):
    csv_text = (
        "Last Name,Contact Full Name,First Name,E-mail Address,Email Opt Out\n"
        "Smith,Ana Smith,Ana,ana@x.com,1\n"
        ",,,ana@x.com,yes\n"
    )
    resp = check(client, csv_text, template="salesforce-contacts")
    found = found_rules(resp)
    assert (1, "Contact Full Name", "salesforce_full_name") in found
    assert (2, "Last Name", "required") in found
    assert (2, "E-mail Address", "unique") not in found
    assert (2, "Email Opt Out", "allowed") in found


def test_salesforce_leads_rules(client):
    csv_text = (
        "Company,Last Name,Lead Status,Email,Full Name,First Name\n"
        "Acme,Smith,,ana@x.com,Ana Smith,Ana\n"
        ",Jones,New,ana@x.com,,\n"
    )
    resp = check(client, csv_text, template="salesforce-leads")
    found = found_rules(resp)
    assert (1, "Lead Status", "required") in found
    assert (1, "Full Name", "salesforce_full_name") in found
    assert (2, "Company", "required") in found
    assert (2, "Email", "unique") not in found


def test_mailchimp_rules(client):
    csv_text = (
        "Email Address,First Name\n"
        "ana@x.com,Ana\n"
        "ana@x.com,Ana Again\n"
        "noreply@x.com,Robot\n"
        "not-an-email,Bad\n"
    )
    resp = check(client, csv_text, template="mailchimp-audience")
    found = found_rules(resp)
    assert (2, "Email Address", "unique") in found
    assert (3, "Email Address", "mailchimp_role_address") in found
    assert (4, "Email Address", "type") in found


def test_woocommerce_rules(client):
    csv_text = (
        "Name,Type,SKU,Parent,Regular price,Visibility in catalog,Stock\n"
        "Shirt,simple,SH-1,,20,visible,5\n"
        "Shirt Blue,variation,SH-1,,22,visible,parent\n"
        ",bogus,SH-2,,-1,everywhere,many\n"
        "Shirt Green,variation,,SH-1,22,visible,3\n"
    )
    resp = check(client, csv_text, template="woocommerce-products")
    found = found_rules(resp)
    assert (2, "SKU", "unique") in found
    assert (2, "Parent", "woocommerce_variation") in found
    assert (3, "Name", "required") in found
    assert (3, "Type", "woocommerce_type") in found
    assert (3, "Regular price", "range") in found
    assert (3, "Visibility in catalog", "allowed") in found
    assert (3, "Stock", "woocommerce_stock") in found
    assert (4, "Parent", "woocommerce_variation") not in found


def test_xero_rules(client):
    csv_text = (
        "Narration,Date,AccountCode,Amount,TrackingName1,TrackingOption1\n"
        "June close,Jun 30 2026,200,100,Region,\n"
        ",,400,-90,,\n"
        "Bad date,2026-06-30,200,10,,\n"
        ",,400,-10,,\n"
    )
    resp = check(client, csv_text, template="xero-manual-journals")
    found = found_rules(resp)
    assert (1, "Amount", "xero_balance") in found
    assert (1, "TrackingName1", "xero_tracking_pair") in found
    assert (3, "Date", "xero_date") in found
    assert (3, "Amount", "xero_balance") not in found


def test_quickbooks_customers_rules(client):
    csv_text = (
        "Customer,Email\n"
        "Acme: West,ana@x.com\n"
        "Acme: West,not-an-email\n"
    )
    resp = check(client, csv_text, template="quickbooks-customers")
    found = found_rules(resp)
    assert (1, "Customer", "quickbooks_name_chars") in found
    assert (2, "Customer", "unique") in found
    assert (2, "Email", "type") in found


def test_quickbooks_vendors_rules(client):
    long_name = "V" * 101
    csv_text = f'Vendor,Email\n"{long_name}",ana@x.com\n,ana@x.com\n'
    resp = check(client, csv_text, template="quickbooks-vendors")
    found = found_rules(resp)
    assert (1, "Vendor", "quickbooks_name_length") in found
    assert (2, "Vendor", "required") in found


def test_netsuite_rules(client):
    csv_text = (
        "External ID,Account,Debit,Credit\n"
        "10008,1000 Checking,100,-\n"
        "10008,1006 Petty Cash,-,90\n"
        "10009,1000 Checking,50,50\n"
    )
    resp = check(client, csv_text, template="netsuite-journal")
    found = found_rules(resp)
    assert (1, "Debit", "netsuite_balance") in found
    assert (3, "Debit", "netsuite_line") in found
    assert (3, "Account", "netsuite_entry_lines") in found


def test_klaviyo_rules(client):
    csv_text = (
        "Email,Phone Number,Email Marketing Consent,"
        "Email Marketing Consent Timestamp\n"
        "ana@x.com,,Subscribed,2026-01-01 10:00:00\n"
        "ana@x.com,,Maybe,1980-01-01\n"
        ",,Subscribed,\n"
    )
    resp = check(client, csv_text, template="klaviyo-list")
    found = found_rules(resp)
    assert (2, "Email", "klaviyo_duplicate") in found
    assert (2, "Email Marketing Consent", "klaviyo_consent") in found
    assert (
        2,
        "Email Marketing Consent Timestamp",
        "klaviyo_consent_timestamp",
    ) in found
    assert (3, "Email", "klaviyo_identifier") in found
    assert (3, "Email Marketing Consent", "klaviyo_consent_identifier") in found


def test_klaviyo_missing_identifier_column(client):
    resp = check(client, "First Name\nAna\n", template="klaviyo-list")
    assert "klaviyo_identifier" in rules(resp)


def test_square_rules(client):
    csv_text = (
        "Token,Item Name,Variation Name,Description,SKU,Category,Price,"
        "Item Type,GTIN\n"
        ",Shirt,Blue,A shirt,SH-1,Clothing,20,Standard,12345678\n"
        ",Shirt,Red,Other shirt,SH-2,Clothing,free,Bogus,123\n"
    )
    resp = check(client, csv_text, template="square-items")
    found = found_rules(resp)
    assert (2, "Price", "square_price") in found
    assert (2, "Item Type", "allowed") in found
    assert (2, "GTIN", "pattern") in found
    assert (2, "Item Name", "square_variation_match") in found


def test_gusto_rules(client):
    csv_text = (
        "Member type,Legal first name,Last name,Email,Start date\n"
        "Employee,Ana,Smith,ana@x.com,01/05/2026\n"
        "Intern,Bob,Jones,ana@x.com,2026-01-05\n"
        ",,Lee,lee@x.com,2026/02/01\n"
    )
    resp = check(client, csv_text, template="gusto-team-members")
    found = found_rules(resp)
    assert (2, "Member type", "allowed") in found
    assert (2, "Start date", "gusto_start_date") in found
    assert (2, "Email", "gusto_duplicate_email") in found
    assert (3, "Legal first name", "required") in found
    assert (3, "Member type", "allowed") not in found


def save_field(resp):
    m = re.search(rb'name="contract" value="([^"]*)"', resp.data)
    return html.unescape(m.group(1).decode())


def save(client, resp):
    return client.post("/check/save", data={"contract": save_field(resp)})


def test_inferred_contract(client):
    csv_text = (
        "customer_id,signup,active,note\n1,2026-01-01,true,\n2,2026-02-01,false,hi\n"
    )
    resp = check(client, csv_text, name="customers.csv")
    body = resp.get_data(as_text=True)
    saved = json.loads(save_field(resp))
    cols = {c["name"]: c for c in saved["columns"]}
    assert saved["name"] == "customers"
    with client.session_transaction() as sess:
        assert not any("contract" in k for k in sess)
    assert "inferred from this file alone" in body
    assert cols["customer_id"] == {
        "name": "customer_id",
        "type": "integer",
        "required": True,
        "unique": True,
    }
    assert cols["signup"]["type"] == "date"
    assert cols["active"]["type"] == "boolean"
    assert cols["note"] == {"name": "note", "type": "string"}
    assert "Contract used" in body


def test_save_contract_through_registration(app, client):
    page = check(
        client, "Email,Lead status\na@x.com,New\n", template="hubspot-contacts"
    )
    assert b"inferred from this file" not in page.data
    resp = save(client, page)
    assert resp.status_code == 302 and resp.location.endswith("/register")
    resp = client.post(
        "/register", data={"username": "saver", "password": "password123"}
    )
    assert resp.status_code == 302 and "/datasets/" in resp.location
    dataset_id = int(resp.location.rstrip("/").split("/")[-1])
    ds = store.get_dataset(app.config["DB_PATH"], dataset_id)
    assert ds["name"] == "HubSpot contacts import"
    assert [c["name"] for c in ds["contract"]["columns"]] == ["Email", "Lead status"]
    with client.session_transaction() as sess:
        assert "pending_contract_token" not in sess
    assert pending_count(app) == 0
    # Later logins land on the dashboard again.
    client.post("/logout")
    resp = client.post("/login", data={"username": "saver", "password": "password123"})
    assert resp.location.endswith("/")


def pending_count(app):
    with sqlite3.connect(app.config["DB_PATH"]) as conn:
        return conn.execute("SELECT COUNT(*) FROM pending_contracts").fetchone()[0]


def test_save_wide_contract_with_long_names(app, client):
    names = [f"c{i:03d}_" + "x" * 95 for i in range(100)]
    page = check(client, ",".join(names) + "\n" + ",".join("v" * 100) + "\n")
    assert page.status_code == 200
    resp = save(client, page)
    assert resp.location.endswith("/register")
    with client.session_transaction() as sess:
        assert len(json.dumps(dict(sess))) < 1000  # token only, no contract
    resp = client.post(
        "/register", data={"username": "wide", "password": "password123"}
    )
    assert "/datasets/" in resp.location
    ds = store.get_dataset(app.config["DB_PATH"], int(resp.location.split("/")[-1]))
    assert [c["name"] for c in ds["contract"]["columns"]] == names


def test_save_logged_in_creates_dataset(app, client):
    client.post("/register", data={"username": "inside", "password": "password123"})
    resp = save(client, check(client, "a,b\n1,2\n"))
    assert resp.status_code == 302 and "/datasets/" in resp.location
    assert pending_count(app) == 0


def test_save_rejects_bad_form_contract(app, client):
    for bad in ("", "not json", "[]", json.dumps({"columns": []}), "[" * 100_000):
        resp = client.post("/check/save", data={"contract": bad})
        assert resp.location.endswith("/check")
    assert pending_count(app) == 0


def test_pending_claim_is_one_time_and_expires(app):
    db = app.config["DB_PATH"]
    store.init_db(db)
    assert store.add_pending_contract(db, "t1", {"name": "x"}, 200, 100, 10)
    assert store.take_pending_contract(db, "t1", 150) == {"name": "x"}
    assert store.take_pending_contract(db, "t1", 150) is None
    store.add_pending_contract(db, "t2", {"name": "y"}, 200, 100, 10)
    assert store.take_pending_contract(db, "t2", 200) is None  # expired
    assert pending_count(app) == 0
    store.add_pending_contract(db, "t3", {"name": "z"}, 200, 100, 1)
    assert not store.add_pending_contract(db, "t4", {"name": "z"}, 200, 100, 1)
    # Expired rows are purged and no longer count toward the cap.
    assert store.add_pending_contract(db, "t5", {"name": "z"}, 400, 300, 1)


def test_pending_token_stored_as_hash(app):
    db = app.config["DB_PATH"]
    store.init_db(db)
    assert store.add_pending_contract(db, "secret-tok", {"name": "x"}, 200, 100, 10)
    with sqlite3.connect(db) as conn:
        (stored,) = conn.execute("SELECT token FROM pending_contracts").fetchone()
    assert stored == hashlib.sha256(b"secret-tok").hexdigest()
    assert store.take_pending_contract(db, stored, 150) is None  # hash is not a token
    assert store.take_pending_contract(db, "secret-tok", 150) == {"name": "x"}


def test_expired_pending_contract_creates_no_dataset(app, client):
    save(client, check(client, "a,b\n1,2\n"))
    with sqlite3.connect(app.config["DB_PATH"]) as conn:
        conn.execute("UPDATE pending_contracts SET expires_at = 0")
    resp = client.post(
        "/register", data={"username": "late", "password": "password123"}
    )
    assert resp.location.endswith("/")
    with sqlite3.connect(app.config["DB_PATH"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0] == 0
    assert pending_count(app) == 0


def test_sanitize_drops_untrusted_fields():
    import checker

    out = checker.sanitize_contract(
        {
            "name": "x",
            "columns": [
                {
                    "name": "a",
                    "type": "evil",
                    "pattern": "(a+)+$",
                    "required": "yes",
                    "allowed": "nope",
                    "extra": 1,
                },
                {"name": "b", "pattern": "[A-Za-z0-9-]+"},
                "junk",
            ]
            + [{"name": f"c{i}"} for i in range(200)],
        }
    )
    a, b = out["columns"][0], out["columns"][1]
    assert a == {
        "name": "a",
        "type": "string",
        "required": False,
        "unique": False,
        "min": None,
        "max": None,
        "pattern": None,
        "allowed": None,
    }
    assert b["pattern"] == "[A-Za-z0-9-]+"
    assert len(out["columns"]) == 99  # 100-entry slice, one is junk
    assert checker.sanitize_contract("nope") is None


def test_sanitize_rejects_non_finite_min():
    import checker

    cols = [
        {"name": n, "min": v}
        for n, v in (
            ("a", float("nan")),
            ("b", float("inf")),
            ("c", -float("inf")),
            ("d", 2),
        )
    ]
    out = checker.sanitize_contract({"name": "x", "columns": cols})
    assert [c["min"] for c in out["columns"]] == [None, None, None, 2.0]
    # json.loads accepts NaN and Infinity literals, so the form path can carry them.
    raw = json.loads(
        '{"columns": [{"name": "a", "min": NaN}, {"name": "b", "min": Infinity}]}'
    )
    assert [c["min"] for c in checker.sanitize_contract(raw)["columns"]] == [None, None]


def test_rate_limit(app, client):
    app.config["CHECKER_RATE_LIMIT"] = 2
    assert check(client, "a\n1\n").status_code == 200
    assert check(client, "a\n1\n").status_code == 200
    resp = check(client, "a\n1\n")
    assert resp.status_code == 429
    assert b"try again" in resp.data


def test_row_cap(client):
    resp = check(client, "a\n" + "1\n" * 2001)
    assert resp.status_code == 400
    assert b"2000 data rows" in resp.data
    assert check(client, "a\n" + "1\n" * 2000).status_code == 200


def test_wrong_file_type_rejected(client):
    resp = check(client, "a,b\n1,2\n", name="data.txt")
    assert resp.status_code == 400 and b".csv, .xlsx, .json, or .ndjson" in resp.data
    resp = check(client, "a,b\n1,2\n", name="data.xlsx")
    assert resp.status_code == 400 and b"not a valid XLSX" in resp.data
    resp = check(client, _xlsx_bytes([["a"], [1]]), name="macro.xlsm")
    assert resp.status_code == 400


def test_bad_csv_errors(client):
    assert b"Duplicate column" in check(client, "a,A\n1,2\n").data
    assert b"no data rows" in check(client, "a,b\n").data
    assert b"empty" in check(client, "").data


def test_zip_bomb_rejected(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/big.xml", b"\0" * (51 * 1024 * 1024))
    assert len(buf.getvalue()) < 1024 * 1024
    resp = check(client, buf.getvalue(), name="bomb.xlsx")
    assert resp.status_code == 400
    assert b"too large" in resp.data


def test_robots_and_sitemap(client):
    assert b"Sitemap: https://localhost/sitemap.xml" in client.get("/robots.txt").data
    body = client.get("/sitemap.xml").get_data(as_text=True)
    for path in (
        "/",
        "/check",
        "/check/shopify-products",
        "/check/hubspot-contacts",
        "/check/quickbooks-journal",
        *("/check/" + slug for slug in NEW_TEMPLATE_SLUGS),
    ):
        assert f"<loc>https://localhost{path}</loc>" in body


# ---- process-wide abuse control ------------------------------------------------


def test_concurrency_limit_returns_busy(app, client):
    app.config["CHECKER_MAX_CONCURRENT"] = 1
    with app.test_request_context():
        assert checker._admit() is None  # another request holds the only slot
        resp = check(client, "a\n1\n")
        assert resp.status_code == 429 and b"busy" in resp.data
        checker._release()
    assert check(client, "a\n1\n").status_code == 200
    assert app.extensions["checker_gate"]["active"] == 0


def test_global_hourly_cap(app):
    app.config["CHECKER_GLOBAL_HOURLY"] = 2
    for _ in range(2):  # separate clients: the session throttle does not apply
        assert check(app.test_client(), "a\n1\n").status_code == 200
    resp = check(app.test_client(), "a\n1\n")
    assert resp.status_code == 429 and b"hourly limit" in resp.data


def test_slot_released_after_errors(app, client, monkeypatch):
    assert check(client, "a,a\n1,2\n").status_code == 400
    assert app.extensions["checker_gate"]["active"] == 0

    def boom(*a):
        raise RuntimeError("parser crashed")

    monkeypatch.setattr(checker, "read_upload", boom)
    with pytest.raises(RuntimeError):
        check(client, "a\n1\n")
    assert app.extensions["checker_gate"]["active"] == 0


# ---- parser bounds ---------------------------------------------------------------


def test_scanned_row_cap_counts_blank_rows(client):
    resp = check(client, "a\n" + "\n" * 10_001 + "1\n")
    assert resp.status_code == 400 and b"blank rows included" in resp.data


def test_raw_row_width_cap(client):
    resp = check(client, "a\n1" + "," * 1000 + "\n")
    assert resp.status_code == 400 and b"up to 1000 per row" in resp.data


def test_total_text_cap(client, monkeypatch):
    monkeypatch.setattr(checker_parsing, "MAX_TEXT_CHARS", 20)
    assert check(client, "abc\n" + "x" * 10 + "\n").status_code == 200
    resp = check(client, "abc\n" + "x" * 30 + "\n")
    assert resp.status_code == 400 and b"characters of cell text" in resp.data


def test_extra_nonblank_fields_rejected(client):
    resp = check(client, "a,b\n1,2\n3,4,5\n")
    assert resp.status_code == 400
    assert b"Data row 2 has 3 fields but the header has 2" in resp.data
    assert check(client, "a,b\n1,2,,\n").status_code == 200  # trailing blanks
    assert payload(check(client, "a,b\n1,2\n3\n"))["rows"][1] == ["3", ""]
    resp = check(client, _xlsx_bytes([["a", "b"], [1, 2], [3, None, "x"]]), "w.xlsx")
    assert resp.status_code == 400
    assert b"Data row 2 has 3 fields but the header has 2" in resp.data


def _with_dimension(data, ref):
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            body = src.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                body, n = re.subn(
                    rb'<dimension ref="[^"]*"', b'<dimension ref="%s"' % ref, body
                )
                assert n == 1
            out.writestr(info.filename, body)
    return buf.getvalue()


def test_xlsx_declared_range_is_not_trusted(client):
    content = _xlsx_bytes([["a", "b"], [1, 2]])
    huge = _with_dimension(content, b"A1:XFD1048576")
    resp = check(client, huge, name="huge.xlsx")
    assert resp.status_code == 200
    assert payload(resp)["rows"] == [["1", "2"]]
    # A range narrower than the real cells must not hide an extra value.
    short = _with_dimension(_xlsx_bytes([["a", "b"], [1, 2, 3]]), b"A1:B2")
    resp = check(client, short, name="short.xlsx")
    assert resp.status_code == 400 and b"3 fields" in resp.data


def test_xlsx_bad_cell_during_iteration_is_400(client):
    # A numeric cell whose value is not a number only fails when openpyxl
    # reads the row, after load_workbook has already succeeded.
    src = zipfile.ZipFile(io.BytesIO(_xlsx_bytes([["a"], [1]])))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            body = src.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                body, n = re.subn(rb"<v>1</v>", b"<v>not-a-number</v>", body)
                assert n == 1
            out.writestr(info.filename, body)
    resp = check(client, buf.getvalue(), name="bad.xlsx")
    assert resp.status_code == 400 and b"not a valid XLSX" in resp.data


def test_xlsx_iteration_keeps_check_error_caps(client, monkeypatch):
    monkeypatch.setattr(checker_parsing, "MAX_SCANNED_ROWS", 1)
    resp = check(client, _xlsx_bytes([["a"], [1]]), name="caps.xlsx")
    assert resp.status_code == 400 and b"blank rows included" in resp.data


def test_zip_with_lying_size_rejected(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/big.xml", b"\0" * (51 * 1024 * 1024))
    data = bytearray(buf.getvalue())
    # Declare 1000 bytes in both the local header and the central directory.
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    data[local + 22 : local + 26] = (1000).to_bytes(4, "little")
    data[central + 24 : central + 28] = (1000).to_bytes(4, "little")
    resp = check(client, bytes(data), name="liar.xlsx")
    assert resp.status_code == 400
    assert b"too large" in resp.data or b"not a valid XLSX" in resp.data


# ---- result privacy and safety ---------------------------------------------------


def test_result_is_not_cached(client):
    resp = check(client, "a\n1\n")
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["Pragma"] == "no-cache"
    assert b"rows were not stored" in resp.data
    assert b"never your rows" in resp.data and b"30 minutes" in resp.data


def test_script_closing_cell_stays_inside_json(client):
    evil = "</script><script>alert(1)</script><!--"
    resp = check(client, f"note\n{evil}\n")
    assert b"</script><script>alert(1)" not in resp.data
    assert (
        b"<!--" not in resp.data.split(b'id="check-payload">')[1].split(b"</script>")[0]
    )
    assert payload(resp)["rows"] == [[evil]]


DOWNLOAD_HARNESS = r"""
const fs = require("fs");
const [scriptPath, payloadPath, kind] = process.argv.slice(2);
let out = "";
globalThis.Blob = class { constructor(parts) { out = parts.join(""); } };
globalThis.URL = { createObjectURL() { return "blob:x"; }, revokeObjectURL() {} };
const buttons = ["clean", "bad", "violations"].map((k) => ({
  k, textContent: k, getAttribute() { return k; },
  setAttribute() {}, removeAttribute() {},
  addEventListener(_, f) { this.f = f; },
}));
globalThis.document = {
  getElementById() { return { textContent: fs.readFileSync(payloadPath, "utf8") }; },
  querySelectorAll() { return buttons; },
  createElement() { return { click() {}, remove() {} }; },
  body: { appendChild() {} },
};
// Runs the result page's own inline download script against the stubs above.
eval(fs.readFileSync(scriptPath, "utf8"));
buttons.find((b) => b.k === kind).f();
process.stdout.write(out);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_downloads_neutralize_formulas(client, tmp_path):
    resp = check(
        client,
        '=cmd,＠header\n"=HYPERLINK(""x"")",@SUM(A1)\n+1,-2\n',
    )
    body = resp.get_data(as_text=True)
    data_json = body.split('id="check-payload">')[1].split("</script>")[0]
    script = re.split(
        r'<script(?: nonce="[^"]+")?>',
        body.split('id="check-payload">')[1],
    )[1].split("</script>")[0]
    (tmp_path / "dl.js").write_text(script)
    download_payload = json.loads(data_json)
    # Exercise prefixes directly because the checker strips whitespace during parsing.
    download_payload["rows"].append(["\nvalue", "  ＝value"])
    (tmp_path / "payload.json").write_text(json.dumps(download_payload))
    (tmp_path / "harness.js").write_text(DOWNLOAD_HARNESS)
    out = subprocess.run(
        [
            "node",
            str(tmp_path / "harness.js"),
            str(tmp_path / "dl.js"),
            str(tmp_path / "payload.json"),
            "clean",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    rows = list(csv.reader(io.StringIO(out.lstrip("﻿"))))
    assert rows == [
        ["'=cmd", "'＠header"],
        ["'=HYPERLINK(\"x\")", "'@SUM(A1)"],
        ["'+1", "'-2"],
        ["'\nvalue", "'  ＝value"],
    ]
