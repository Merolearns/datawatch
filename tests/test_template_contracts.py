"""Track I: template contracts in-app and checker template suggestion."""

import io
import json
import re

import pytest

import checker
import events
import datasets
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "templates.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "template-user", "password": "password123"},
    )
    return client


def saved_events(db, event_type):
    with events.connect(db) as conn:
        rows = conn.execute(
            "SELECT * FROM measurement_events WHERE event_type = ? ORDER BY id",
            (event_type,),
        ).fetchall()
    return [
        dict(row, properties=json.loads(row["properties_json"])) for row in rows
    ]


def user_id(db):
    return store.get_user(db, "template-user")["id"]


def check(client, csv_text, template="infer"):
    return client.post(
        "/check",
        data={
            "template": template,
            "file": (io.BytesIO(csv_text.encode()), "data.csv"),
        },
        content_type="multipart/form-data",
    )


# --- Suggestion matching rule ---


def test_suggest_every_template_full_header_matches_itself():
    for slug, tpl in checker.TEMPLATES.items():
        header = [c["name"] for c in tpl["columns"]]
        assert checker.suggest_template(header) == (slug, len(header), len(header))


@pytest.mark.parametrize(
    "header,slug",
    [
        (["Title", "URL handle", "Price", "SKU"], "shopify-products"),
        (["Email", "First name", "Last name", "Lifecycle stage"], "hubspot-contacts"),
        (
            ["Journal No.", "Journal Date", "Account Name", "Debits", "Credits"],
            "quickbooks-journal",
        ),
        (
            ["Email", "First Name", "Last Name", "Email Marketing Consent"],
            "klaviyo-list",
        ),
        (
            ["Customer", "Email", "Bill Street", "Bill City"],
            "quickbooks-customers",
        ),
        (
            ["Narration", "Date", "AccountCode", "Amount"],
            "xero-manual-journals",
        ),
        (
            ["title", "url HANDLE", "price", "sku", "Custom Field"],
            "shopify-products",
        ),
    ],
)
def test_suggest_strong_subsets(header, slug):
    suggestion = checker.suggest_template(header)
    assert suggestion is not None and suggestion[0] == slug


@pytest.mark.parametrize(
    "header",
    [
        # Generic contacts match several templates equally.
        ["Email", "First Name", "Last Name", "Phone Number"],
        ["Email", "First Name", "Last Name"],
        # Too few matching headers.
        ["Title", "URL handle", "Price"],
        # Must-have column missing (no Title).
        ["URL handle", "Price", "SKU", "Status", "Vendor"],
        # Most headers unexplained by any template.
        ["Title", "URL handle", "Price", "SKU", "A", "B", "C", "D"],
        # Weak product file shared by WooCommerce, Shopify, and Square.
        ["Name", "SKU", "Price", "Description"],
        # Ambiguous: HubSpot and Klaviyo evidence in one file.
        [
            "Email",
            "First Name",
            "Last Name",
            "Lifecycle stage",
            "Email Marketing Consent",
        ],
        # Klaviyo shape without any identifier column.
        [
            "First Name",
            "Last Name",
            "Email Marketing Consent",
            "SMS Marketing Consent",
        ],
        ["order_id", "email", "amount", "status", "created_at"],
    ],
)
def test_suggest_weak_or_ambiguous_files_get_none(header):
    assert checker.suggest_template(header) is None


def test_suggest_ignores_bom_and_whitespace():
    header = ["\ufeffTitle", " URL handle ", "Price", "SKU"]
    assert checker.suggest_template(header)[0] == "shopify-products"


def test_template_contract_is_a_fresh_copy():
    contract = checker.template_contract("shopify-products")
    contract["columns"][0]["name"] = "Mutated"
    assert checker.TEMPLATES["shopify-products"]["columns"][0]["name"] == "Title"
    assert checker.template_contract("nope") is None


# --- Dataset creation picker ---


def test_picker_lists_all_templates(authed):
    page = authed.get("/datasets/new").get_data(as_text=True)
    assert "Start from a vendor template" in page
    for slug, tpl in checker.TEMPLATES.items():
        assert f'value="{slug}"' in page
        assert tpl["name"] in page


def test_picker_prefills_builder_for_review(authed, db):
    page = authed.get("/datasets/new?template=quickbooks-journal")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "QuickBooks Online journal import draft to review" in body
    assert "Nothing has been saved yet" in body
    assert "Remove any column your" in body
    assert "cross-row checks" in body
    assert "intuit.com" in body or "quickbooks" in body.lower()
    for column in checker.TEMPLATES["quickbooks-journal"]["columns"]:
        assert f'value="{column["name"]}"' in body
    assert 'name="contract_origin" value="template"' in body
    assert 'name="template_slug" value="quickbooks-journal"' in body
    assert store.list_datasets(db, user_id(db)) == []


def test_picker_rejects_unknown_template(authed):
    page = authed.get("/datasets/new?template=nope")
    assert page.status_code == 400
    assert b"That template does not exist" in page.data


def test_picker_quota_precheck(authed, db, monkeypatch):
    contract = checker.template_contract("gusto-team-members")
    store.create_dataset(db, user_id(db), contract["name"], contract)
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    page = authed.get("/datasets/new?template=gusto-team-members")
    assert page.status_code == 400
    assert b"Dataset limit reached" in page.data


def builder_form(contract, origin="template", slug="quickbooks-journal"):
    form = {
        "dataset_name": contract["name"],
        "contract_origin": origin,
        "template_slug": slug,
        "col_name": [],
        "col_type": [],
        "col_required": [],
        "col_unique": [],
        "col_min": [],
        "col_max": [],
        "col_pattern": [],
        "col_allowed": [],
    }
    for column in contract["columns"]:
        form["col_name"].append(column["name"])
        form["col_type"].append(column["type"])
        form["col_required"].append("yes" if column["required"] else "no")
        form["col_unique"].append("yes" if column["unique"] else "no")
        form["col_min"].append(
            "" if column["min"] is None else str(column["min"])
        )
        form["col_max"].append(
            "" if column["max"] is None else str(column["max"])
        )
        form["col_pattern"].append(column["pattern"] or "")
        form["col_allowed"].append(", ".join(column["allowed"] or []))
    return form


def test_save_template_contract_creates_dataset_and_event(authed, db):
    contract = checker.template_contract("quickbooks-journal")
    resp = authed.post("/datasets/new", data=builder_form(contract))
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db))
    assert len(datasets) == 1
    saved = store.get_dataset(db, datasets[0]["id"])
    assert [c["name"] for c in saved["contract"]["columns"]] == [
        c["name"] for c in contract["columns"]
    ]
    events_saved = saved_events(db, "contract_saved")
    assert len(events_saved) == 1
    assert events_saved[0]["properties"]["origin"] == "template"
    assert events_saved[0]["properties"]["template_slug"] == "quickbooks-journal"


def test_save_template_validation_error_preserves_draft(authed, db):
    contract = checker.template_contract("quickbooks-journal")
    form = builder_form(contract)
    form["col_name"][1] = form["col_name"][0]  # duplicate column
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "listed twice" in body
    assert "QuickBooks Online journal import draft to review" in body
    assert 'name="template_slug" value="quickbooks-journal"' in body
    assert store.list_datasets(db, user_id(db)) == []


def test_save_template_quota_enforced_at_save(authed, db, monkeypatch):
    contract = checker.template_contract("gusto-team-members")
    store.create_dataset(db, user_id(db), contract["name"], contract)
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    resp = authed.post(
        "/datasets/new",
        data=builder_form(contract, slug="gusto-team-members"),
    )
    assert resp.status_code == 400
    assert b"limit" in resp.data.lower()
    assert len(store.list_datasets(db, user_id(db))) == 1


# --- Checker suggestion rendering and event ---

SHOPIFY_CSV = (
    "Title,URL handle,Price,SKU\n"
    "Hat,hat,10,H-1\n"
    "Cap,cap,12,C-1\n"
)


def test_inferred_check_suggests_template_and_records_event(client, db):
    resp = check(client, SHOPIFY_CSV)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "This looks like a Shopify product import file" in body
    assert "4 of 4 headers match" in body
    assert "/check/shopify-products" in body
    assert "upload the file again" in body
    suggested = saved_events(db, "checker_template_suggested")
    assert len(suggested) == 1
    assert suggested[0]["properties"] == {"template_slug": "shopify-products"}


def test_inferred_check_generic_file_no_suggestion(client, db):
    resp = check(
        client,
        "Email,First Name,Last Name,Phone Number\n"
        "a@example.com,Ada,Lovelace,555-0100\n",
    )
    assert resp.status_code == 200
    assert "This looks like" not in resp.get_data(as_text=True)
    assert saved_events(db, "checker_template_suggested") == []


def test_template_check_never_suggests(client, db):
    resp = check(client, SHOPIFY_CSV, template="shopify-products")
    assert resp.status_code == 200
    assert "This looks like" not in resp.get_data(as_text=True)
    assert saved_events(db, "checker_template_suggested") == []


# --- Template page next step ---


def test_template_page_offers_save_as_recurring(client):
    page = client.get("/check/quickbooks-journal").get_data(as_text=True)
    assert "Get this file every week?" in page
    assert "Save full template (7 columns)" in page
    assert "Save required columns only (3 of 7 columns)" in page
    assert 'name="template" value="quickbooks-journal"' in page
    assert "every documented" in page
    assert "cross-row checks on this page" in page
    assert "/datasets/new?template=quickbooks-journal" in page


def extract_save_contract(page):
    match = re.search(r'name="contract" value="([^"]+)"', page)
    assert match
    import html

    return html.unescape(match.group(1))


def test_template_page_save_through_registration(client, db):
    page = client.get("/check/gusto-team-members").get_data(as_text=True)
    resp = client.post(
        "/check/save",
        data={
            "contract": extract_save_contract(page),
            "template": "gusto-team-members",
        },
    )
    assert resp.status_code == 302 and resp.location.endswith("/register")
    resp = client.post(
        "/register",
        data={"username": "gusto-user", "password": "password123"},
    )
    assert resp.status_code == 302
    user = store.get_user(db, "gusto-user")
    datasets = store.list_datasets(db, user["id"])
    assert len(datasets) == 1
    saved = store.get_dataset(db, datasets[0]["id"])
    assert [c["name"] for c in saved["contract"]["columns"]] == [
        c["name"] for c in checker.TEMPLATES["gusto-team-members"]["columns"]
    ]
    events_saved = saved_events(db, "contract_saved")
    assert events_saved[-1]["properties"]["origin"] == "template"
    assert events_saved[-1]["properties"]["template_slug"] == "gusto-team-members"


def test_template_page_save_logged_in_creates_dataset(authed, db):
    page = authed.get("/check/mailchimp-audience").get_data(as_text=True)
    resp = authed.post(
        "/check/save",
        data={
            "contract": extract_save_contract(page),
            "template": "mailchimp-audience",
        },
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db))
    assert len(datasets) == 1
    assert datasets[0]["name"] == "Mailchimp audience import"
