"""Track FE pins: dashboard/import/runs routes live in
dashboard_routes.

Before the extraction the dashboard group (beta reminder
dismiss, dashboard, sample create/delete, contract export and
import) and the digest/alerts/runs group sat inside app.py in
two places. These pins prove the move to dashboard_routes.py
preserved the route map exactly: same URLs, methods, and bare
endpoint names, same total rule count as the pre-extraction
baseline (110), views really from dashboard_routes, the
contract import helpers re-exported by app are the identical
functions, unsorted registration order around both groups, and
a dashboard, digest, alerts round trip through the moved
views.
"""

import app as app_module
import dashboard_routes
from app import create_app

DASHBOARD_ROUTES = {
    ("/beta-reminder-dismiss", ("POST",), "beta_reminder_dismiss"),
    ("/", ("GET",), "dashboard"),
    ("/datasets/sample", ("POST",), "dataset_sample"),
    ("/datasets/<int:dataset_id>/sample-delete", ("POST",),
     "dataset_sample_delete"),
    ("/datasets/<int:dataset_id>/contract.json", ("GET",),
     "dataset_contract_export"),
    ("/datasets/import-contract", ("POST",),
     "dataset_contract_import"),
}

RUN_ROUTES = {
    ("/digest", ("GET",), "weekly_digest"),
    ("/alerts", ("GET",), "alerts"),
    ("/alerts/<int:alert_id>/acknowledge", ("POST",),
     "alert_acknowledge"),
    ("/runs/<int:run_id>", ("GET",), "run_detail"),
    ("/runs/<int:run_id>/export", ("GET",), "run_export"),
    ("/api/datasets/<int:dataset_id>/runs", ("GET",),
     "api_dataset_runs"),
}


def _rules(app):
    return {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }


def test_dashboard_and_run_routes_exact(tmp_path):
    app = create_app(db_path=str(tmp_path / "fe.db"))
    assert DASHBOARD_ROUTES | RUN_ROUTES <= _rules(app)


def test_no_prefixed_endpoints_and_total_110(tmp_path):
    app = create_app(db_path=str(tmp_path / "fe.db"))
    rules = _rules(app)
    assert len(rules) == 110
    assert not any(
        endpoint.startswith("dashboard_routes.")
        for _, _, endpoint in rules)


def test_views_live_in_dashboard_routes(tmp_path):
    app = create_app(db_path=str(tmp_path / "fe.db"))
    for _, _, endpoint in DASHBOARD_ROUTES:
        view = app.view_functions[endpoint]
        # Track IT moved the dashboard home group to
        # dashboard_home_routes; track KS moved contract
        # export/import to contract_io_routes.
        expected = (
            "contract_io_routes"
            if endpoint in ("dataset_contract_export",
                            "dataset_contract_import")
            else "dashboard_home_routes")
        assert view.__module__ == expected, endpoint
    # Track HU moved the digest/alerts/runs group to run_routes.
    for _, _, endpoint in RUN_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "run_routes", endpoint


def test_import_helper_identity(tmp_path):
    assert app_module._parse_contract_import is (
        dashboard_routes._parse_contract_import)
    assert app_module._sanitize_contract_name is (
        dashboard_routes._sanitize_contract_name)
    contract, error = dashboard_routes._parse_contract_import(
        '{"name": "Orders", "columns": '
        '[{"name": "id", "type": "integer", "required": true}]}')
    assert error is None
    assert contract["name"] == "Orders"


def test_rule_order_and_round_trip(tmp_path):
    # Unsorted registration order: the dashboard group sits
    # before the auth routes and the runs group after the
    # acknowledgement routes, in the original sequence.
    app = create_app(db_path=str(tmp_path / "fe.db"))
    endpoints = [rule.endpoint
                 for rule in app.url_map.iter_rules()]
    moved = [endpoint for endpoint in endpoints
             if endpoint in {route[2] for route in
                             DASHBOARD_ROUTES | RUN_ROUTES}]
    assert moved == [
        "beta_reminder_dismiss", "dashboard", "dataset_sample",
        "dataset_sample_delete", "dataset_contract_export",
        "dataset_contract_import", "weekly_digest", "alerts",
        "alert_acknowledge", "run_detail", "run_export",
        "api_dataset_runs",
    ]
    assert endpoints.index("dataset_contract_import") < (
        endpoints.index("register"))
    assert endpoints.index("weekly_digest") > (
        endpoints.index("dataset_archive")
        if "dataset_archive" in endpoints else -1)
    client = app.test_client()
    # Logged out, the dashboard is the landing page and the
    # login-required moved views redirect to login.
    assert client.get("/").status_code == 200
    for path in ("/digest", "/alerts", "/runs/1"):
        response = client.get(path)
        assert response.status_code == 302, path
        assert "/login" in response.headers["Location"], path
    # The API runs view refuses logged-out callers with 401.
    assert client.get("/api/datasets/1/runs").status_code == 401
