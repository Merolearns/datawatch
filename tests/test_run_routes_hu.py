"""Track HU pins: digest/alerts/runs routes live in run_routes.

The group moved verbatim out of dashboard_routes.py. These pins
prove the re-exports are the identical functions, the leaf
imports without dashboard_routes, the route map is unchanged
(same URLs, methods, bare endpoints, total 110, views from
run_routes), and the moved views round trip for a signed-in
user while refusing signed-out callers.
"""

import subprocess
import sys

import dashboard_routes
import run_routes
from app import create_app

MOVED = [
    "weekly_digest",
    "alerts",
    "alert_acknowledge",
    "run_detail",
    "run_export",
    "api_dataset_runs",
    "register_runs",
]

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


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(dashboard_routes, name) is getattr(
            run_routes, name), name


def test_leaf_imports_without_dashboard_routes():
    code = (
        "import sys; import run_routes; "
        "assert 'dashboard_routes' not in sys.modules; "
        "print(run_routes.register_runs.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "run_routes"


def test_routes_exact_total_and_view_module(tmp_path):
    app = create_app(db_path=str(tmp_path / "hu.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert RUN_ROUTES <= rules
    assert len(rules) == 110
    for _, _, endpoint in RUN_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "run_routes", endpoint


def test_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(db_path=str(tmp_path / "hu.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    for path in ("/digest", "/alerts", "/runs/1", "/runs/1/export"):
        response = client.get(path)
        assert response.status_code == 302, path
        assert "/login" in response.headers["Location"], path
    assert client.get("/api/datasets/1/runs").status_code == 401
    client.post(
        "/register",
        data={"username": "hu_user", "password": "password123"},
    )
    assert client.get("/digest").status_code == 200
    assert client.get("/alerts").status_code == 200
    assert client.get("/runs/999").status_code == 404
    assert client.get("/runs/999/export").status_code == 404
    assert client.get("/api/datasets/999/runs").status_code == 404
