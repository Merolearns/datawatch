"""Track KS pins: contract import/export routes live in
contract_io_routes.

The sanitize/parse helpers and the export/import views moved
verbatim from dashboard_routes.py. These pins prove identity
across the re-export, leaf import without dashboard_routes or
app, exact routes with total 110 and registration order, and
an import/export round trip.
"""

import json
import subprocess
import sys

import app as app_module
import contract_io_routes
import dashboard_routes
import store
from app import create_app

MOVED = [
    "_CONTRACT_COLUMN_KEYS",
    "_keep_contract_key",
    "CONTRACT_EXPORT_FORMAT",
    "CONTRACT_IMPORT_MAX_BYTES",
    "_sanitize_contract_name",
    "_parse_contract_import",
    "dataset_contract_export",
    "dataset_contract_import",
]

IO_ROUTES = {
    ("/datasets/<int:dataset_id>/contract.json", ("GET",),
     "dataset_contract_export"),
    ("/datasets/import-contract", ("POST",),
     "dataset_contract_import"),
}


def test_identity_across_reexport():
    for name in MOVED:
        assert getattr(dashboard_routes, name) is getattr(
            contract_io_routes, name), name
    assert app_module._parse_contract_import is (
        contract_io_routes._parse_contract_import)
    assert app_module._sanitize_contract_name is (
        contract_io_routes._sanitize_contract_name)


def test_leaf_imports_without_dashboard_routes_or_app():
    code = (
        "import sys; import contract_io_routes; "
        "assert 'dashboard_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_exact_routes_total_and_order(tmp_path):
    app = create_app(db_path=str(tmp_path / "ks.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert IO_ROUTES <= rules
    assert len(rules) == 110
    for _, _, endpoint in IO_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "contract_io_routes", endpoint
    endpoints = [rule.endpoint for rule in app.url_map.iter_rules()]
    group = [endpoint for endpoint in endpoints if endpoint in {
        "beta_reminder_dismiss", "dashboard", "dataset_sample",
        "dataset_sample_delete", "dataset_contract_export",
        "dataset_contract_import"}]
    assert group == [
        "beta_reminder_dismiss", "dashboard", "dataset_sample",
        "dataset_sample_delete", "dataset_contract_export",
        "dataset_contract_import",
    ]


def test_import_export_round_trip(tmp_path):
    db = str(tmp_path / "ks.db")
    app = create_app(db_path=db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    refused = client.get("/datasets/1/contract.json")
    assert refused.status_code == 302
    assert "/login" in refused.headers["Location"]
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    bad = client.post(
        "/datasets/import-contract",
        data={"contract_json": "not json"})
    assert bad.status_code == 400
    payload = {
        "name": "Orders",
        "columns": [
            {"name": "id", "type": "integer", "required": True},
            {"name": "total", "type": "number"},
        ],
    }
    created = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)})
    assert created.status_code == 302
    user = store.get_user(db, "owner")
    dataset = max(
        store.list_datasets(db, user["id"]), key=lambda d: d["id"])
    exported = client.get(
        f"/datasets/{dataset['id']}/contract.json")
    assert exported.status_code == 200
    assert exported.headers["Cache-Control"] == "no-store"
    body = json.loads(exported.get_data(as_text=True))
    assert body["format"] == contract_io_routes.CONTRACT_EXPORT_FORMAT
    assert body["contract"]["name"] == "Orders"
    assert [c["name"] for c in body["contract"]["columns"]] == [
        "id", "total"]
