"""Track IT pins: dashboard home routes live in
dashboard_home_routes.

The dashboard renderer, beta reminder dismiss, dashboard
view, and sample create/delete views moved verbatim from
dashboard_routes.py. These pins prove identity across the
re-export, leaf import without dashboard_routes or app,
exact routes with total 110 and registration order, and a
signed-out plus signed-in dashboard and sample round trip.
"""

import subprocess
import sys

import dashboard_home_routes
import dashboard_routes
import onboarding
import store
from app import create_app

MOVED = [
    "_render_dashboard",
    "_beta_state_with_dismiss",
    "beta_reminder_dismiss",
    "dashboard",
    "dataset_sample",
    "dataset_sample_delete",
]

HOME_ROUTES = {
    ("/beta-reminder-dismiss", ("POST",), "beta_reminder_dismiss"),
    ("/", ("GET",), "dashboard"),
    ("/datasets/sample", ("POST",), "dataset_sample"),
    ("/datasets/<int:dataset_id>/sample-delete", ("POST",),
     "dataset_sample_delete"),
}


def test_identity_across_reexport():
    for name in MOVED:
        assert getattr(dashboard_routes, name) is getattr(
            dashboard_home_routes, name), name
    assert dashboard_home_routes._issue_create_token is (
        dashboard_routes._issue_create_token)


def test_leaf_imports_without_dashboard_routes_or_app():
    code = (
        "import sys; import dashboard_home_routes; "
        "assert 'dashboard_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_exact_routes_total_and_order(tmp_path):
    app = create_app(db_path=str(tmp_path / "it.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert HOME_ROUTES <= rules
    assert len(rules) == 110
    for _, _, endpoint in HOME_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "dashboard_home_routes", endpoint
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


def test_dashboard_and_sample_round_trip(tmp_path):
    db = str(tmp_path / "it.db")
    app = create_app(db_path=db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    # Signed out: landing at /, sample refused to login.
    assert client.get("/").status_code == 200
    refused = client.post("/datasets/sample", data={})
    assert refused.status_code == 302
    assert "/login" in refused.headers["Location"]
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    assert client.get("/").status_code == 200
    created = client.post("/datasets/sample", data={})
    assert created.status_code == 302
    user = store.get_user(db, "owner")
    sample = onboarding.find_sample_dataset(db, user["id"])
    assert sample is not None
    deleted = client.post(
        f"/datasets/{sample['id']}/sample-delete", data={})
    assert deleted.status_code == 302
    assert onboarding.find_sample_dataset(db, user["id"]) is None
    assert client.get("/").status_code == 200
