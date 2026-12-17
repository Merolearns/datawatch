"""Track N: duplicate delivery detection and header aliases."""

import json
import re

import pytest

import checker
import contract_diff
import engine
import monitor
import netguard
import onboarding
import profile
import ingest_account
import recurring
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
ALIAS_CONTRACT = {
    "name": "contacts",
    "columns": [
        {
            "name": "email",
            "type": "email",
            "required": True,
            "aliases": ["Email Address", "e-mail"],
        },
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
CLEAN = "order_id,amount\n1,10\n2,20\n"
OTHER = "order_id,amount\n1,10\n2,21\n"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(ingest_account, "ingest_limiter", recurring.KeyRateLimiter())
    monkeypatch.setattr(
        ingest_account, "account_ingest_limiter", recurring.KeyRateLimiter(limit=120)
    )


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123", "accept_beta": "1", "accept_limits": "1"})
    return c


def make_dataset(db, contract=CONTRACT, name="orders"):
    user = store.get_user(db, "owner")
    return store.create_dataset(db, user["id"], name, contract)


def make_key(client):
    page = client.post("/account/api-keys", data={"name": "ci"}).get_data(
        as_text=True
    )
    return re.search(r'value="(dw_live_[^"]+)"', page).group(1)


def run(db, dataset_id, text=CLEAN, source="manual"):
    dataset = store.get_dataset(db, dataset_id)
    return monitor.execute_run(db, dataset, text, "orders.csv", source=source)


# --- Content hash definition ---


def test_content_hash_normalizes_format_noise():
    base = engine.content_hash(CLEAN)
    assert engine.content_hash(CLEAN.replace("\n", "\r\n")) == base
    assert engine.content_hash("\ufeff" + CLEAN) == base
    assert engine.content_hash('order_id,amount\n"1",10\n2,"20"\n\n\n') == base
    assert engine.content_hash(" order_id , amount \n1,10\n2,20\n") == base
    # Same table as XLSX/JSON stored text hashes identically.
    header, rows = ["order_id", "amount"], [
        {"order_id": "1", "amount": "10"},
        {"order_id": "2", "amount": "20"},
    ]
    assert engine.content_hash(engine.table_to_csv_text(header, rows)) == base


def test_content_hash_content_matters():
    base = engine.content_hash(CLEAN)
    assert engine.content_hash(OTHER) != base
    # Row order, column order, and exact cell text all matter.
    assert engine.content_hash("order_id,amount\n2,20\n1,10\n") != base
    assert engine.content_hash("amount,order_id\n10,1\n20,2\n") != base
    assert engine.content_hash("order_id,amount\n1,10 \n2,20\n") != base


# --- Duplicate flag matrix ---


def test_manual_duplicate_flagged_score_unchanged(client, db):
    dataset_id = make_dataset(db)
    first_id, first = run(db, dataset_id)
    assert first["duplicate_of_run_id"] is None
    second_id, second = run(db, dataset_id)
    assert second["duplicate_of_run_id"] == first_id
    assert second["score"] == first["score"] == 100.0
    assert second["summary"]["errors"] == 0
    stored = store.get_run(db, second_id)
    assert stored["duplicate_of_run_id"] == first_id
    assert stored["content_hash"] == engine.content_hash(CLEAN)
    # A third identical delivery duplicates the second, not the first.
    third_id, third = run(db, dataset_id)
    assert third["duplicate_of_run_id"] == second_id
    # Different content is not a duplicate.
    _id, changed = run(db, dataset_id, OTHER)
    assert changed["duplicate_of_run_id"] is None


def test_duplicate_surfaces(client, db):
    dataset_id = make_dataset(db)
    run(db, dataset_id)
    second_id, _ = run(db, dataset_id)
    page = client.get(f"/runs/{second_id}").get_data(as_text=True)
    assert "Duplicate delivery" in page
    dashboard = client.get("/").get_data(as_text=True)
    assert "Duplicate delivery" in dashboard
    dataset_page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Duplicate" in dataset_page
    runs = client.get(f"/api/datasets/{dataset_id}/runs").get_json()
    assert runs[0]["duplicate_of_run_id"] == runs[1]["id"]
    assert runs[1]["duplicate_of_run_id"] is None
    # Share page carries the flag for the client.
    resp = client.post(f"/runs/{second_id}/share", data={"expires_days": "7"})
    url = re.search(
        r'value="(http[^"]+/share/[^"]+)"', resp.get_data(as_text=True)
    ).group(1)
    share_page = client.get("/share/" + url.rsplit("/", 1)[1]).get_data(
        as_text=True
    )
    assert "Duplicate delivery" in share_page


def test_scheduled_recheck_never_flagged_or_compared(client, db):
    dataset_id = make_dataset(db)
    first_id, _ = run(db, dataset_id)
    recheck_id, recheck = run(db, dataset_id, source="scheduled")
    assert recheck["duplicate_of_run_id"] is None
    assert store.get_run(db, recheck_id)["duplicate_of_run_id"] is None
    # The next real delivery still compares against the first delivery.
    _id, again = run(db, dataset_id)
    assert again["duplicate_of_run_id"] == first_id


def test_api_duplicate_and_idempotent_replay(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "text/csv"}
    first = client.post(
        f"/api/datasets/{dataset_id}/ingest", data=CLEAN, headers=headers
    )
    assert first.status_code == 201
    assert first.get_json()["duplicate"] is False
    assert first.get_json()["duplicate_of_run_id"] is None
    second = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data=CLEAN,
        headers={**headers, "Idempotency-Key": "delivery-2"},
    )
    body = second.get_json()
    assert body["duplicate"] is True
    assert body["duplicate_of_run_id"] == first.get_json()["run_id"]
    # Idempotent replay of delivery-2: stored response, no new run.
    replay = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data=CLEAN,
        headers={**headers, "Idempotency-Key": "delivery-2"},
    )
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.get_json()["run_id"] == body["run_id"]
    assert len(store.list_runs(db, dataset_id)) == 2


def test_url_fetch_duplicate(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://data.example.com/x.csv"}
    )
    monkeypatch.setattr(
        netguard, "fetch_https_file", lambda url, **kw: (CLEAN.encode(), "text/csv")
    )
    first = client.post(f"/datasets/{dataset_id}/fetch-now")
    first_id = int(first.headers["Location"].rsplit("/", 1)[1])
    assert store.get_run(db, first_id)["duplicate_of_run_id"] is None
    second = client.post(f"/datasets/{dataset_id}/fetch-now")
    second_id = int(second.headers["Location"].rsplit("/", 1)[1])
    assert store.get_run(db, second_id)["duplicate_of_run_id"] == first_id


def test_legacy_run_without_hash_never_matches(client, db):
    dataset_id = make_dataset(db)
    dataset = store.get_dataset(db, dataset_id)
    result = engine.validate(engine.parse_csv_text(CLEAN), CONTRACT)
    legacy_id = store.save_run(
        db, dataset_id, "orders.csv", result, source="manual",
        source_csv_text=CLEAN,
    )
    assert store.get_run(db, legacy_id)["content_hash"] is None
    _id, fresh = run(db, dataset_id)
    assert fresh["duplicate_of_run_id"] is None
    assert dataset["id"] == dataset_id


def test_cross_format_duplicate(client, db):
    dataset_id = make_dataset(db)
    first_id, _ = run(db, dataset_id)
    dataset = store.get_dataset(db, dataset_id)
    payload = json.dumps(
        [{"order_id": 1, "amount": 10}, {"order_id": 2, "amount": 20}]
    ).encode()
    _id, result = monitor.execute_run(
        db, dataset, None, "orders.json", source="api", json_bytes=payload
    )
    assert result["duplicate_of_run_id"] == first_id


# --- Alias validation rules ---


@pytest.mark.parametrize(
    "columns",
    [
        [{"name": "email", "aliases": ["a"] * 6}],
        [{"name": "email", "aliases": ["x" * 101]}],
        [{"name": "email", "aliases": [" Email "]}],
        [{"name": "email", "aliases": [""]}],
        [{"name": "email", "aliases": ["email"]}],
        [{"name": "email", "aliases": ["Email", "Email"]}],
        [{"name": "email"}, {"name": "contact", "aliases": ["email"]}],
        [{"name": "contact", "aliases": ["email"]}, {"name": "email"}],
        [
            {"name": "a", "aliases": ["shared"]},
            {"name": "b", "aliases": ["shared"]},
        ],
        [{"name": "email", "aliases": "Email Address"}],
        [{"name": "email", "aliases": [42]}],
    ],
)
def test_alias_contract_validation(columns):
    with pytest.raises(ValueError):
        engine.validate_contract({"name": "t", "columns": columns})


def test_alias_contract_valid():
    engine.validate_contract(ALIAS_CONTRACT)
    engine.validate_contract({"columns": [{"name": "email", "aliases": None}]})
    engine.validate_contract({"columns": [{"name": "email", "aliases": []}]})


# --- Alias validation behavior ---


def test_alias_accepted_and_reported():
    rows = [
        {"Email Address": "a@example.com", "amount": "5"},
        {"Email Address": "not-an-email", "amount": "-1"},
    ]
    result = engine.validate(rows, ALIAS_CONTRACT)
    assert result["column_sources"] == {"email": "Email Address"}
    rules = {(v["column"], v["rule"]) for v in result["violations"]}
    assert rules == {("email", "type"), ("amount", "range")}
    assert result["column_stats"]["email"]["violations"] == 1
    profiles = profile.profile_columns(rows, ALIAS_CONTRACT)
    assert profiles["email"]["rows"] == 2
    assert "missing" not in profiles["email"]


def test_alias_canonical_arrival_not_reported():
    rows = [{"email": "a@example.com", "amount": "5"}]
    result = engine.validate(rows, ALIAS_CONTRACT)
    assert result["column_sources"] == {}
    assert result["passed"]


def test_alias_matching_is_case_sensitive():
    rows = [{"email address": "a@example.com", "amount": "5"}]
    result = engine.validate(rows, ALIAS_CONTRACT)
    assert result["column_sources"] == {}
    assert {(v["column"], v["rule"]) for v in result["violations"]} == {
        ("email", "missing_column")
    }


def test_alias_conflict_canonical_and_alias():
    rows = [{"email": "a@example.com", "Email Address": "b@example.com",
             "amount": "5"}]
    result = engine.validate(rows, ALIAS_CONTRACT)
    conflicts = [v for v in result["violations"] if v["rule"] == "alias_conflict"]
    assert len(conflicts) == 1
    assert "email" in conflicts[0]["message"]
    assert "Email Address" in conflicts[0]["message"]
    # Values are checked under the canonical name, deterministically.
    assert result["passed"] is False
    assert result["summary"]["errors"] == 1


def test_alias_conflict_two_aliases():
    rows = [{"Email Address": "a@example.com", "e-mail": "b@example.com",
             "amount": "5"}]
    result = engine.validate(rows, ALIAS_CONTRACT)
    conflicts = [v for v in result["violations"] if v["rule"] == "alias_conflict"]
    assert len(conflicts) == 1
    assert result["column_sources"] == {"email": "Email Address"}


def test_alias_run_stores_sources_and_pages_show(client, db):
    dataset_id = make_dataset(db, ALIAS_CONTRACT, "contacts")
    text = "Email Address,amount\na@example.com,5\n"
    run_id, result = run(db, dataset_id, text)
    assert result["column_sources"] == {"email": "Email Address"}
    assert store.get_run(db, run_id)["column_sources"] == {
        "email": "Email Address"
    }
    page = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert "Header aliases used" in page
    assert "Email Address" in page


def test_alias_api_column_sources(client, db):
    dataset_id = make_dataset(db, ALIAS_CONTRACT, "contacts")
    key = make_key(client)
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data="e-mail,amount\na@example.com,5\n",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "text/csv"},
    )
    assert resp.status_code == 201
    assert resp.get_json()["column_sources"] == {"email": "e-mail"}


# --- Builder, export/import, diff ---

BUILDER_FORM = {
    "dataset_name": "contacts",
    "col_name": ["email", "amount"],
    "col_type": ["email", "number"],
    "col_required": ["yes", "yes"],
    "col_unique": ["no", "no"],
    "col_min": ["", "0"],
    "col_max": ["", ""],
    "col_pattern": ["", ""],
    "col_allowed": ["", ""],
    "col_aliases": ["Email Address, e-mail", ""],
}


def test_builder_saves_aliases_and_edit_prefills(client, db):
    resp = client.post("/datasets/new", data=BUILDER_FORM)
    assert resp.status_code == 302
    dataset_id = int(resp.headers["Location"].rstrip("/").rsplit("/", 1)[1])
    contract = store.get_dataset(db, dataset_id)["contract"]
    assert contract["columns"][0]["aliases"] == ["Email Address", "e-mail"]
    assert contract["columns"][1]["aliases"] is None
    edit = client.get(f"/datasets/{dataset_id}/edit").get_data(as_text=True)
    assert "Email Address, e-mail" in edit


def test_builder_alias_collision_rejected(client, db):
    form = dict(BUILDER_FORM)
    form["col_aliases"] = ["amount", ""]
    resp = client.post("/datasets/new", data=form)
    assert resp.status_code == 200  # builder re-renders with the error
    assert "already an alias of" in resp.get_data(as_text=True)
    assert store.list_datasets(db, store.get_user(db, "owner")["id"]) == []


def test_contract_export_import_round_trip_aliases(client, db):
    dataset_id = make_dataset(db, ALIAS_CONTRACT, "contacts")
    exported = client.get(f"/datasets/{dataset_id}/contract.json").get_json()
    assert exported["contract"]["columns"][0]["aliases"] == [
        "Email Address",
        "e-mail",
    ]
    resp = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(exported)},
    )
    assert resp.status_code == 302
    new_id = int(resp.headers["Location"].rstrip("/").rsplit("/", 1)[1])
    contract = store.get_dataset(db, new_id)["contract"]
    assert contract["columns"][0]["aliases"] == ["Email Address", "e-mail"]


def test_contract_import_invalid_alias_rejected(client, db):
    payload = {
        "name": "bad",
        "columns": [
            {"name": "email", "aliases": ["amount"]},
            {"name": "amount"},
        ],
    }
    resp = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 400
    assert store.list_datasets(db, store.get_user(db, "owner")["id"]) == []


def test_version_diff_shows_alias_changes():
    before = {"columns": [{"name": "email", "type": "email"}]}
    after = {
        "columns": [
            {"name": "email", "type": "email", "aliases": ["Email Address"]}
        ]
    }
    diff = contract_diff.contract_diff(before, after)
    assert diff["changed"] == [
        {
            "column": "email",
            "changes": ["Header aliases: not set to Email Address"],
        }
    ]
    # Implicit empty vs explicit empty is not a change.
    same = contract_diff.contract_diff(
        {"columns": [{"name": "email", "aliases": []}]},
        {"columns": [{"name": "email"}]},
    )
    assert same["changed"] == []


def test_template_and_inferred_contracts_have_no_aliases():
    for tpl in checker.TEMPLATES.values():
        for column in tpl["columns"]:
            assert not column.get("aliases")
    inferred = checker.infer_contract(
        "x", ["email", "amount"], [["a@example.com", "5"]] * 25
    )
    for column in inferred["columns"]:
        assert not column.get("aliases")
    sample = onboarding.SAMPLE_CONTRACT
    for column in sample["columns"]:
        assert not column.get("aliases")
