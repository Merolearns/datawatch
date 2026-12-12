"""Track V: example contract gallery for recurring files with no vendor
standard. Examples share the template shape and flows (gated checker,
save-as-recurring, contract builder) but are labeled fictional examples,
never vendor templates."""

import json

import pytest

import checker
import events
import examples
import store
from app import create_app


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "examples.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "example-user", "password": "password123"},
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


SLUGS = list(examples.EXAMPLES)


def test_gallery_has_the_six_wedge_examples():
    assert SLUGS == [
        "monthly-sales-export",
        "payroll-hours",
        "inventory-count",
        "ad-spend-export",
        "bank-transactions",
        "invoice-register",
    ]
    # No slug collides with a vendor template.
    assert not set(SLUGS) & set(checker.TEMPLATES)


def test_examples_index_renders_and_labels_fiction(client):
    resp = client.get("/examples")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Example contracts" in body
    assert "invented" in body
    for slug, ex in examples.EXAMPLES.items():
        assert f"/examples/{slug}" in body
        assert ex["name"] in body


@pytest.mark.parametrize("slug", SLUGS)
def test_example_page_renders(client, slug):
    ex = examples.EXAMPLES[slug]
    resp = client.get(f"/examples/{slug}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert ex["name"] in body
    assert "example contract with invented sample data" in body
    assert "What breaks when this file is wrong" in body
    assert ex["breaks"][:60] in body
    for column in ex["columns"]:
        assert column["name"] in body
    assert f"/examples/{slug}/sample.csv" in body
    assert f"{ex['planted_errors']} planted errors" in body
    assert f"/datasets/new?example={slug}" in body
    assert "Save as recurring contract" in body
    # The checker form is bound to this example.
    assert f'name="template" value="{slug}"' in body


def test_unknown_example_is_404(client):
    assert client.get("/examples/nope").status_code == 404
    assert client.get("/examples/nope/sample.csv").status_code == 404


@pytest.mark.parametrize("slug", SLUGS)
def test_sample_download(client, slug):
    resp = client.get(f"/examples/{slug}/sample.csv")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert f"{slug}-sample.csv" in resp.headers["Content-Disposition"]
    assert resp.get_data(as_text=True) == examples.EXAMPLES[slug]["sample"]


@pytest.mark.parametrize("slug", SLUGS)
def test_sample_planted_errors_flag(slug):
    # The count printed on the example page must match what the
    # checker actually flags in the sample.
    ex = examples.EXAMPLES[slug]
    header, rows, _ = checker.read_csv(ex["sample"].encode())
    _, result, _ = checker.run_check(slug, "sample.csv", header, rows)
    assert result["summary"]["errors"] == ex["planted_errors"]
    assert not result["passed"]


def test_checker_bound_to_example_via_paste(client):
    slug = "payroll-hours"
    resp = client.post(
        "/check",
        data={"template": slug, "paste_text": examples.EXAMPLES[slug]["sample"]},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Payroll hours sheet" in body
    assert "Inferred contract" not in body
    assert "regular_hours" in body
    # Save form carries the example slug, not "inferred".
    assert f'name="template" value="{slug}"' in body


def test_checker_example_clean_file_passes(client):
    resp = client.post(
        "/check",
        data={
            "template": "invoice-register",
            "paste_text": (
                "invoice_number,customer,issue_date,due_date,amount,"
                "tax_amount,status,currency\n"
                "INV-1,Acme Studio,2026-11-01,2026-12-01,100,8,paid,USD\n"
            ),
        },
    )
    body = resp.get_data(as_text=True)
    assert "100.0/100, Pass" in body


def test_checker_example_missing_needed_column_flags(client):
    # due_date is needed; leaving it out of the file is an error, while
    # absent optional columns are disclosed, not flagged.
    resp = client.post(
        "/check",
        data={
            "template": "invoice-register",
            "paste_text": (
                "invoice_number,customer,issue_date,amount,status\n"
                "INV-1,Acme Studio,2026-11-01,100,paid\n"
            ),
        },
    )
    body = resp.get_data(as_text=True)
    assert "due_date" in body
    assert "Contract columns not in this file, so not checked" in body
    assert "tax_amount" in body


def test_examples_never_suggested_as_templates():
    for ex in examples.EXAMPLES.values():
        header = [c["name"] for c in ex["columns"]]
        suggestion = checker.suggest_template(header)
        assert suggestion is None or suggestion[0] in checker.TEMPLATES


def test_save_example_logged_out_then_register(client, db):
    resp = client.post(
        "/check/save",
        data={"template": "payroll-hours", "contract": "{}"},
    )
    assert resp.status_code == 302
    assert "/register" in resp.headers["Location"]
    resp = client.post(
        "/register",
        data={"username": "example-user", "password": "password123"},
    )
    assert resp.status_code == 302
    user = store.get_user(db, "example-user")
    datasets = store.list_datasets(db, user["id"])
    assert len(datasets) == 1
    contract = store.get_dataset(db, datasets[0]["id"])["contract"]
    assert contract["name"] == "Payroll hours sheet (example)"
    by_name = {c["name"]: c for c in contract["columns"]}
    # Max rules survive the pending-contract round trip.
    assert by_name["regular_hours"]["max"] == 80
    assert by_name["overtime_hours"]["max"] == 40
    assert by_name["employee_id"]["unique"] is True


def test_save_example_logged_in_rebuilds_server_side(authed, db):
    # A tampered hidden contract field cannot change what is saved.
    resp = authed.post(
        "/check/save",
        data={
            "template": "inventory-count",
            "contract": json.dumps(
                {"name": "Tampered", "columns": [{"name": "x"}]}
            ),
        },
    )
    assert resp.status_code == 302
    user = store.get_user(db, "example-user")
    datasets = store.list_datasets(db, user["id"])
    assert len(datasets) == 1
    saved = store.get_dataset(db, datasets[0]["id"])["contract"]
    assert saved["name"] == "Inventory count (example)"
    by_name = {c["name"]: c for c in saved["columns"]}
    assert by_name["sku"]["pattern"] == "[A-Za-z0-9-]+"


def test_builder_offers_examples_beside_templates(authed):
    body = authed.get("/datasets/new").get_data(as_text=True)
    assert "Start from a vendor template" in body
    assert "Start from an example contract" in body
    for ex in examples.EXAMPLES.values():
        assert ex["name"] in body


def test_builder_example_prefill_and_review(authed):
    resp = authed.get("/datasets/new?example=monthly-sales-export")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Monthly client sales export draft to review" in body
    assert "Nothing has been saved yet" in body
    assert 'value="order_id"' in body
    assert 'name="contract_origin" value="example"' in body
    assert 'name="example_slug" value="monthly-sales-export"' in body


def test_builder_unknown_example_is_400(authed):
    resp = authed.get("/datasets/new?example=nope")
    assert resp.status_code == 400
    assert "That example does not exist" in resp.get_data(as_text=True)


def test_builder_save_from_example_keeps_max(authed, db):
    contract = checker.example_contract("payroll-hours")
    form = {
        "dataset_name": contract["name"],
        "contract_origin": "example",
        "example_slug": "payroll-hours",
        "template_slug": "",
        "template_variant": "full",
        "col_name": [c["name"] for c in contract["columns"]],
        "col_type": [c["type"] for c in contract["columns"]],
        "col_required": [
            "yes" if c["required"] else "no" for c in contract["columns"]
        ],
        "col_unique": [
            "yes" if c["unique"] else "no" for c in contract["columns"]
        ],
        "col_min": [
            "" if c["min"] is None else str(c["min"])
            for c in contract["columns"]
        ],
        "col_max": [
            "" if c["max"] is None else str(c["max"])
            for c in contract["columns"]
        ],
        "col_pattern": [c["pattern"] or "" for c in contract["columns"]],
        "col_allowed": [
            ", ".join(c["allowed"] or []) for c in contract["columns"]
        ],
        "col_aliases": ["" for _ in contract["columns"]],
    }
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 302
    user = store.get_user(db, "example-user")
    datasets = store.list_datasets(db, user["id"])
    assert len(datasets) == 1
    saved = store.get_dataset(db, datasets[0]["id"])["contract"]
    by_name = {c["name"]: c for c in saved["columns"]}
    assert by_name["regular_hours"]["max"] == 80


def test_landing_and_checker_link_gallery(client):
    landing = client.get("/").get_data(as_text=True)
    assert "/examples" in landing
    assert "Example contracts" in landing
    check = client.get("/check").get_data(as_text=True)
    assert "/examples" in check
    for slug in SLUGS:
        assert f"/examples/{slug}" in check


def test_sitemap_includes_examples(client):
    body = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/examples</loc>" in body
    for slug in SLUGS:
        assert f"/examples/{slug}</loc>" in body


def test_sanitize_keeps_numeric_and_date_limits():
    contract = checker.sanitize_contract(
        {
            "name": "Limits",
            "columns": [
                {"name": "hours", "type": "number", "min": 0, "max": 80},
                {
                    "name": "day",
                    "type": "date",
                    "min": "2026-01-01",
                    "max": "2026-12-31",
                },
                {"name": "bad", "type": "number", "max": "soon"},
                {"name": "boolmax", "type": "number", "max": True},
            ],
        }
    )
    by_name = {c["name"]: c for c in contract["columns"]}
    assert by_name["hours"]["max"] == 80
    assert by_name["day"]["min"] == "2026-01-01"
    assert by_name["day"]["max"] == "2026-12-31"
    assert by_name["bad"]["max"] is None
    assert by_name["boolmax"]["max"] is None


def test_measurement_example_page_and_run(client, db):
    assert client.get("/examples/payroll-hours").status_code == 200
    client.post(
        "/check",
        data={
            "template": "payroll-hours",
            "paste_text": examples.EXAMPLES["payroll-hours"]["sample"],
        },
    )
    views = saved_events(db, "checker_page_view")
    assert any(
        e["properties"].get("page") == "example"
        and e["properties"].get("template_slug") == "payroll-hours"
        for e in views
    )
    runs = saved_events(db, "checker_run_completed")
    assert runs
    assert runs[-1]["properties"]["template_slug"] == "payroll-hours"


def test_measurement_contract_saved_origin_example(client, db):
    client.post(
        "/check/save", data={"template": "ad-spend-export", "contract": "{}"}
    )
    client.post(
        "/register",
        data={"username": "example-user", "password": "password123"},
    )
    saved = saved_events(db, "contract_saved")
    assert saved
    assert saved[-1]["properties"]["origin"] == "example"
    assert saved[-1]["properties"]["template_slug"] == "ad-spend-export"


def _builder_form(contract, slug):
    cols = contract["columns"]
    return {
        "dataset_name": contract["name"],
        "contract_origin": "example",
        "example_slug": slug,
        "template_slug": "",
        "template_variant": "full",
        "col_name": [c["name"] for c in cols],
        "col_type": [c["type"] for c in cols],
        "col_required": ["yes" if c["required"] else "no" for c in cols],
        "col_unique": ["yes" if c["unique"] else "no" for c in cols],
        "col_min": ["" if c["min"] is None else str(c["min"]) for c in cols],
        "col_max": ["" if c["max"] is None else str(c["max"]) for c in cols],
        "col_pattern": [c["pattern"] or "" for c in cols],
        "col_allowed": [", ".join(c["allowed"] or []) for c in cols],
        "col_aliases": ["" for _ in cols],
    }


@pytest.mark.parametrize("slug", SLUGS)
def test_builder_round_trip_matches_direct_save(authed, db, slug):
    # Saving through the builder must preserve every rule the direct
    # save keeps: unique, allowed, pattern, min, max, required.
    contract = checker.example_contract(slug)
    resp = authed.post("/datasets/new", data=_builder_form(contract, slug))
    assert resp.status_code == 302
    user = store.get_user(db, "example-user")
    datasets = store.list_datasets(db, user["id"])
    saved = store.get_dataset(db, datasets[-1]["id"])["contract"]
    assert saved["name"] == contract["name"]
    expected = [{**c, "aliases": None} for c in contract["columns"]]
    assert saved["columns"] == expected


def test_sanitize_rejects_inverted_ranges():
    assert checker.sanitize_contract(
        {
            "name": "Bad",
            "columns": [{"name": "n", "type": "number", "min": 10, "max": 5}],
        }
    ) is None
    assert checker.sanitize_contract(
        {
            "name": "Bad",
            "columns": [
                {
                    "name": "d",
                    "type": "date",
                    "min": "2026-12-31",
                    "max": "2026-01-01",
                }
            ],
        }
    ) is None
