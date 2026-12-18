"""Track KK pins: new-dataset view lives in builder_new_routes.

The /datasets/new GET/POST view moved verbatim out of
builder_routes.py. These pins prove the re-export is the
identical function, the leaf imports without builder_routes,
the route map is unchanged (same URL, methods, bare
endpoint, total 110, view from the leaf, registration
order kept), and the moved view round trips for a signed-in
user while refusing signed-out callers.
"""

import subprocess
import sys

import builder_forms
import builder_infer_routes
import builder_new_routes
import builder_routes
import checker
import datasets
import engine
import route_helpers
import store
from app import create_app


def test_moved_name_identical():
    assert builder_routes.dataset_new is (
        builder_new_routes.dataset_new)
    assert builder_new_routes.dataset_new.__module__ == (
        "builder_new_routes")
    # Leaf globals are the identical objects the resident
    # view resolved before the move.
    assert builder_new_routes.checker is checker
    assert builder_new_routes.datasets is datasets
    assert builder_new_routes.engine is engine
    assert builder_new_routes.store is store
    assert builder_new_routes._parse_contract_form is (
        builder_forms._parse_contract_form)
    assert builder_new_routes._builder_prefill is (
        builder_forms._builder_prefill)
    assert builder_new_routes._builder_rule_prefill is (
        builder_forms._builder_rule_prefill)
    assert builder_new_routes._builder_list_prefill is (
        builder_forms._builder_list_prefill)
    assert builder_new_routes._render_dataset_new is (
        builder_infer_routes._render_dataset_new)
    assert builder_new_routes._resolve_create_token is (
        route_helpers.resolve_create_token)
    assert builder_new_routes._secret_ring_kwargs is (
        route_helpers.secret_ring_kwargs)


def test_leaf_imports_without_builder_routes():
    code = (
        "import sys; import builder_new_routes; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules; "
        "print(builder_new_routes.dataset_new.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "builder_new_routes"


def test_route_exact_total_and_view_module(tmp_path):
    app = create_app(db_path=str(tmp_path / "kk.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/datasets/new", ("GET", "POST"),
            "dataset_new") in rules
    assert len(rules) == 110
    view = app.view_functions["dataset_new"]
    assert view.__wrapped__.__module__ == "builder_new_routes"
    endpoints = [rule.endpoint
                 for rule in app.url_map.iter_rules()]
    assert endpoints.index("dataset_infer") < endpoints.index(
        "dataset_new") < endpoints.index("dataset_detail")


def test_new_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(db_path=str(tmp_path / "kk.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    response = client.get("/datasets/new")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    client.post(
        "/register",
        data={"username": "kk_user", "password": "password123"},
    )
    assert client.get("/datasets/new").status_code == 200
    bad = client.get("/datasets/new?template=nope")
    assert bad.status_code == 400
    created = client.post(
        "/datasets/new",
        data={
            "dataset_name": "kk orders",
            "col_name": ["order_id"],
            "col_type": ["string"],
            "col_required": ["yes"],
            "col_unique": ["no"],
            "col_min": [""],
            "col_max": [""],
            "col_pattern": [""],
            "col_allowed": [""],
            "col_aliases": [""],
            "col_severity": ["error"],
            "col_date_format": [""],
        },
    )
    assert created.status_code == 302
    assert "/datasets/" in created.headers["Location"]
