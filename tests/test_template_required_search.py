"""Track K: required-only template save and dashboard search/filter."""

import datetime
import html
import json
import re
import types

import pytest

import checker
import events
import health
import datasets
import store
from app import create_app

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 6, 10, 15, 0, tzinfo=UTC)
CONTRACT = {
    "name": "Weekly orders",
    "columns": [
        {
            "name": "order_id",
            "type": "integer",
            "required": True,
            "unique": True,
            "min": 1,
            "max": None,
            "pattern": None,
            "allowed": None,
        }
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "required.db")


@pytest.fixture
def client(db):
    app = create_app(db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(db)
    return app.test_client()


@pytest.fixture
def authed(client):
    client.post(
        "/register",
        data={"username": "required-user", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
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


def user_id(db, username="required-user"):
    return store.get_user(db, username)["id"]


def required_names(slug):
    tpl = checker.TEMPLATES[slug]
    must_have = tpl.get("must_have") or set()
    return [
        c["name"]
        for c in tpl["columns"]
        if c["name"] in must_have or c.get("required")
    ]


def extract_contract(page, variant):
    match = re.search(
        r'name="contract" value="([^"]+)">\s*'
        r'<input type="hidden" name="template" value="[^"]+">\s*'
        rf'<input type="hidden" name="template_variant" value="{variant}">',
        page,
    )
    assert match, variant
    return html.unescape(match.group(1))


# --- Required-column definition and disclosure counts ---


def test_required_columns_are_must_have_plus_required_flag():
    for slug, tpl in checker.TEMPLATES.items():
        columns = checker.template_required_columns(slug)
        assert [c["name"] for c in columns] == required_names(slug)
        # Template order is preserved and copies are fresh.
        if columns:
            columns[0]["name"] = "Mutated"
            assert tpl["columns"][0]["name"] != "Mutated" or len(columns) > 1
    assert checker.template_required_columns("nope") is None
    # Klaviyo requires no single column: no honest required-only set.
    assert checker.template_required_columns("klaviyo-list") == []
    assert checker.template_contract("klaviyo-list", "required") is None
    assert checker.template_contract("klaviyo-list", "full") is not None
    assert checker.template_contract("shopify-products", "bogus") is None


@pytest.mark.parametrize("slug", sorted(checker.TEMPLATES))
def test_template_page_discloses_variant_counts(client, slug):
    tpl = checker.TEMPLATES[slug]
    total = len(tpl["columns"])
    required = len(required_names(slug))
    page = client.get(f"/check/{slug}").get_data(as_text=True)
    assert f"Save full template ({total} columns)" in page
    assert 'name="template_variant" value="full"' in page
    if required:
        assert (
            f"Save required columns only ({required} of {total} columns)"
            in page
        )
        assert f"/datasets/new?template={slug}&amp;variant=required" in page
        assert "add optional columns later" in page
    else:
        assert "Save required columns only" not in page
        assert "no required-only contract" in page


# --- Template-page save path, both variants ---


def test_template_page_save_required_logged_in(authed, db):
    page = authed.get("/check/woocommerce-products").get_data(as_text=True)
    resp = authed.post(
        "/check/save",
        data={
            "contract": extract_contract(page, "required"),
            "template": "woocommerce-products",
            "template_variant": "required",
        },
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db))
    assert len(datasets) == 1
    saved = store.get_dataset(db, datasets[0]["id"])
    assert [c["name"] for c in saved["contract"]["columns"]] == ["Name"]
    event = saved_events(db, "contract_saved")[-1]
    assert event["properties"]["origin"] == "template"
    assert event["properties"]["template_slug"] == "woocommerce-products"
    assert event["properties"]["template_variant"] == "required"


def test_template_page_save_full_logged_in(authed, db):
    page = authed.get("/check/woocommerce-products").get_data(as_text=True)
    resp = authed.post(
        "/check/save",
        data={
            "contract": extract_contract(page, "full"),
            "template": "woocommerce-products",
            "template_variant": "full",
        },
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db))
    saved = store.get_dataset(db, datasets[0]["id"])
    assert len(saved["contract"]["columns"]) == 50
    event = saved_events(db, "contract_saved")[-1]
    assert event["properties"]["template_variant"] == "full"


def test_template_page_save_required_through_registration(client, db):
    page = client.get("/check/square-items").get_data(as_text=True)
    resp = client.post(
        "/check/save",
        data={
            "contract": extract_contract(page, "required"),
            "template": "square-items",
            "template_variant": "required",
        },
    )
    assert resp.status_code == 302 and resp.location.endswith("/register")
    resp = client.post(
        "/register",
        data={"username": "square-user", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db, "square-user"))
    assert len(datasets) == 1
    saved = store.get_dataset(db, datasets[0]["id"])
    assert [c["name"] for c in saved["contract"]["columns"]] == required_names(
        "square-items"
    )
    event = saved_events(db, "contract_saved")[-1]
    assert event["properties"]["origin"] == "template"
    assert event["properties"]["template_slug"] == "square-items"
    assert event["properties"]["template_variant"] == "required"


def test_template_page_save_variant_rebuilt_server_side(authed, db):
    # A tampered hidden contract cannot change what the variant saves.
    tampered = json.dumps(
        {"name": "Tampered", "columns": [{"name": "evil", "type": "string"}]}
    )
    resp = authed.post(
        "/check/save",
        data={
            "contract": tampered,
            "template": "mailchimp-audience",
            "template_variant": "required",
        },
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db))
    saved = store.get_dataset(db, datasets[0]["id"])
    assert [c["name"] for c in saved["contract"]["columns"]] == ["Email Address"]


def test_template_page_save_required_unavailable_for_klaviyo(authed, db):
    page = authed.get("/check/klaviyo-list").get_data(as_text=True)
    resp = authed.post(
        "/check/save",
        data={
            "contract": extract_contract(page, "full"),
            "template": "klaviyo-list",
            "template_variant": "required",
        },
    )
    assert resp.status_code == 400
    assert b"no required-only contract" in resp.data
    assert store.list_datasets(db, user_id(db)) == []


def test_template_page_save_quota_unchanged(authed, db, monkeypatch):
    contract = checker.template_contract("gusto-team-members", "required")
    store.create_dataset(db, user_id(db), contract["name"], contract)
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    page = authed.get("/check/gusto-team-members").get_data(as_text=True)
    resp = authed.post(
        "/check/save",
        data={
            "contract": extract_contract(page, "required"),
            "template": "gusto-team-members",
            "template_variant": "required",
        },
    )
    assert resp.status_code == 400
    assert b"limit" in resp.data.lower()
    assert len(store.list_datasets(db, user_id(db))) == 1


# --- Builder prefill path, both variants ---


def builder_form(contract, slug, variant):
    form = {
        "dataset_name": contract["name"],
        "contract_origin": "template",
        "template_slug": slug,
        "template_variant": variant,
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
        form["col_min"].append("" if column["min"] is None else str(column["min"]))
        form["col_max"].append("" if column["max"] is None else str(column["max"]))
        form["col_pattern"].append(column["pattern"] or "")
        form["col_allowed"].append(", ".join(column["allowed"] or []))
    return form


def test_builder_prefill_required_only(authed, db):
    page = authed.get("/datasets/new?template=square-items&variant=required")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "required columns of 13 documented columns" in body or (
        "5" in body and "required column" in body
    )
    for name in required_names("square-items"):
        assert f'value="{name}"' in body
    optional = [
        c["name"]
        for c in checker.TEMPLATES["square-items"]["columns"]
        if c["name"] not in required_names("square-items")
    ]
    for name in optional:
        assert f'value="{name}"' not in body
    assert 'name="template_variant" value="required"' in body
    assert "Switch to the full template (13 columns)" in body
    assert "add any you receive later" in body
    assert store.list_datasets(db, user_id(db)) == []


def test_builder_prefill_full_is_default(authed):
    body = authed.get("/datasets/new?template=square-items").get_data(
        as_text=True
    )
    assert "all" in body and "13 documented columns" in body
    assert 'name="template_variant" value="full"' in body
    assert "Switch to required columns only (5 of 13 columns)" in body
    for column in checker.TEMPLATES["square-items"]["columns"]:
        assert f'value="{column["name"]}"' in body


def test_builder_required_unavailable_and_bad_variant(authed):
    page = authed.get("/datasets/new?template=klaviyo-list&variant=required")
    assert page.status_code == 400
    assert b"no required-only contract" in page.data
    page = authed.get("/datasets/new?template=square-items&variant=bogus")
    assert page.status_code == 400


def test_builder_save_records_variant(authed, db):
    contract = checker.template_contract("xero-manual-journals", "required")
    resp = authed.post(
        "/datasets/new",
        data=builder_form(contract, "xero-manual-journals", "required"),
    )
    assert resp.status_code == 302
    datasets = store.list_datasets(db, user_id(db))
    saved = store.get_dataset(db, datasets[0]["id"])
    assert [c["name"] for c in saved["contract"]["columns"]] == required_names(
        "xero-manual-journals"
    )
    event = saved_events(db, "contract_saved")[-1]
    assert event["properties"]["origin"] == "template"
    assert event["properties"]["template_variant"] == "required"

    contract = checker.template_contract("xero-manual-journals", "full")
    resp = authed.post(
        "/datasets/new",
        data=builder_form(contract, "xero-manual-journals", "full"),
    )
    assert resp.status_code == 302
    event = saved_events(db, "contract_saved")[-1]
    assert event["properties"]["template_variant"] == "full"
    # Second contract milestone carries the variant too.
    second = saved_events(db, "second_contract_created")
    assert second and second[-1]["properties"]["template_variant"] == "full"


def test_builder_validation_error_preserves_variant(authed, db):
    contract = checker.template_contract("square-items", "required")
    form = builder_form(contract, "square-items", "required")
    form["col_name"][1] = form["col_name"][0]
    resp = authed.post("/datasets/new", data=form)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'name="template_variant" value="required"' in body
    assert 'name="template_slug" value="square-items"' in body
    assert store.list_datasets(db, user_id(db)) == []


def test_builder_required_quota_precheck_and_save(authed, db, monkeypatch):
    contract = checker.template_contract("gusto-team-members", "required")
    store.create_dataset(db, user_id(db), contract["name"], contract)
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    page = authed.get("/datasets/new?template=gusto-team-members&variant=required")
    assert page.status_code == 400
    assert b"Dataset limit reached" in page.data
    resp = authed.post(
        "/datasets/new",
        data=builder_form(contract, "gusto-team-members", "required"),
    )
    assert resp.status_code == 400
    assert len(store.list_datasets(db, user_id(db))) == 1


# --- Dashboard search and status filter ---


def make_dataset(db, name):
    return store.create_dataset(db, user_id(db), name, CONTRACT)


def add_run(db, dataset_id, errors=0, score=100.0):
    result = {
        "score": score,
        "total_rows": 2,
        "checks_run": 4,
        "column_stats": {},
        "summary": {"errors": errors, "warnings": 0},
        "violations": [],
    }
    return store.save_run(db, dataset_id, "f.csv", result, source="manual")


def freeze_health_now(monkeypatch):
    class FakeDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    shim = types.SimpleNamespace(
        datetime=FakeDateTime,
        timedelta=datetime.timedelta,
        timezone=datetime.timezone,
    )
    monkeypatch.setattr(health, "datetime", shim)
    monkeypatch.setattr(health.timeutil, "utc_now", lambda: NOW)


@pytest.fixture
def dashboard_datasets(authed, db, monkeypatch):
    freeze_health_now(monkeypatch)
    healthy = make_dataset(db, "Alpha Bakery weekly")
    add_run(db, healthy, errors=0)
    failing = make_dataset(db, "Beta Books weekly")
    add_run(db, failing, errors=3, score=70.0)
    make_dataset(db, "Gamma Gym monthly")
    late = make_dataset(db, "Delta Deli daily")
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE datasets SET created_at = ? WHERE id = ?",
            ("2026-06-01T00:00:00+00:00", late),
        )
    store.upsert_dataset_settings(
        db,
        late,
        {"freshness_time": "09:00", "freshness_utc_offset_minutes": -300},
    )
    return authed


def datasets_section(body):
    """The search form plus datasets table, excluding recent runs/alerts."""
    start = body.index('aria-label="Search and filter datasets"')
    end = body.index("<h2>Import a contract</h2>")
    return body[start:end]


def test_filter_health_pure_matrix():
    rows = [
        {"name": "Alpha", "status": "Healthy"},
        {"name": "beta", "status": "Failing"},
        {"name": "Gamma", "status": "Late"},
        {"name": "Delta", "status": "No data yet"},
    ]
    assert len(health.filter_health(rows)) == 4
    assert [r["name"] for r in health.filter_health(rows, status_filter="late")] == ["Gamma"]
    assert [r["name"] for r in health.filter_health(rows, status_filter="no-data")] == ["Delta"]
    assert [r["name"] for r in health.filter_health(rows, search="ALP")] == ["Alpha"]
    assert health.filter_health(rows, search="alpha", status_filter="failing") == []
    assert len(health.filter_health(rows, status_filter="bogus")) == 4


def test_dashboard_search_by_name(dashboard_datasets):
    body = dashboard_datasets.get("/?q=bakery").get_data(as_text=True)
    section = datasets_section(body)
    assert "Alpha Bakery weekly" in section
    assert "Beta Books weekly" not in section
    assert "Showing 1 of 4 datasets" in body
    assert 'value="bakery"' in body
    assert "Clear filter" in body
    # Problem banner still counts every dataset, filtered or not.
    assert "2 datasets need attention" in body


@pytest.mark.parametrize(
    "status,present,absent",
    [
        ("late", "Delta Deli daily", "Alpha Bakery weekly"),
        ("failing", "Beta Books weekly", "Alpha Bakery weekly"),
        ("no-data", "Gamma Gym monthly", "Alpha Bakery weekly"),
        ("healthy", "Alpha Bakery weekly", "Beta Books weekly"),
        ("all", "Alpha Bakery weekly", "No datasets match"),
    ],
)
def test_dashboard_status_filter(dashboard_datasets, status, present, absent):
    body = dashboard_datasets.get(f"/?status={status}").get_data(as_text=True)
    section = datasets_section(body)
    assert present in section
    assert absent not in section
    assert f'value="{status}" selected' in body


def test_dashboard_combined_search_and_status(dashboard_datasets):
    body = dashboard_datasets.get("/?q=weekly&status=failing").get_data(
        as_text=True
    )
    section = datasets_section(body)
    assert "Beta Books weekly" in section
    assert "Alpha Bakery weekly" not in section
    assert "Showing 1 of 4 datasets" in body


def test_dashboard_empty_result_state(dashboard_datasets):
    resp = dashboard_datasets.get("/?q=no-such-client&status=healthy")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "No datasets match this search." in body
    assert "Clear the filter" in body
    assert "Start with one recurring file" not in body


def test_dashboard_invalid_status_falls_back_to_all(dashboard_datasets):
    body = datasets_section(
        dashboard_datasets.get("/?status=bogus").get_data(as_text=True)
    )
    for name in (
        "Alpha Bakery weekly",
        "Beta Books weekly",
        "Gamma Gym monthly",
        "Delta Deli daily",
    ):
        assert name in body
    assert 'value="all" selected' in body


def test_dashboard_sample_behavior_unchanged(authed, db, monkeypatch):
    freeze_health_now(monkeypatch)
    healthy = make_dataset(db, "Alpha Bakery weekly")
    add_run(db, healthy, errors=0)
    resp = authed.post("/datasets/sample")
    assert resp.status_code == 302
    body = authed.get("/").get_data(as_text=True)
    assert "Sample" in body
    # Sample sorts last in the table and never counts as a problem.
    section = datasets_section(body)
    assert section.index("Alpha Bakery weekly") < section.index(
        "Sample bookkeeping"
    )
    assert "need attention" not in body and "needs attention" not in body
    # Filtering applies to the table; the sample note still shows.
    body = authed.get("/?status=healthy").get_data(as_text=True)
    assert "Alpha Bakery weekly" in datasets_section(body)
    assert "Sample dataset" in body
