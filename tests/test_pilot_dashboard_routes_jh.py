"""Track JH pins: pilot dashboard routes live in
pilot_dashboard_routes.

The milestone constants, dashboard data builder, and admin
pilots page moved verbatim from pilot.py. These pins prove
identity across the re-export, leaf import without pilot or
app, the exact route with total 110 and registration order,
and a refusal plus admin round trip.
"""

import subprocess
import sys

import pytest

import events
import pilot
import pilot_dashboard_routes
from app import create_app

MOVED = [
    "MILESTONE_ACTIVE_PILOTS",
    "MILESTONE_REPEAT_PILOTS",
    "pilot_dashboard",
    "admin_pilots",
]


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "jh.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def test_identity_across_reexport():
    for name in MOVED:
        assert getattr(pilot, name) is getattr(
            pilot_dashboard_routes, name), name
    assert pilot.MILESTONE_ACTIVE_PILOTS == 10
    assert pilot.MILESTONE_REPEAT_PILOTS == 3


def test_leaf_imports_without_pilot_or_app():
    code = (
        "import sys; import pilot_dashboard_routes; "
        "assert 'pilot' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_exact_route_total_and_order(tmp_path):
    app = create_app(db_path=str(tmp_path / "jh.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/admin/pilots", ("GET",), "pilot.admin_pilots") in rules
    assert len(rules) == 110
    view = app.view_functions["pilot.admin_pilots"]
    assert view.__module__ == "pilot_dashboard_routes"
    endpoints = [rule.endpoint for rule in app.url_map.iter_rules()]
    group = [endpoint for endpoint in endpoints if endpoint in {
        "pilot.beta_accept", "pilot.pilot_data_terms",
        "pilot.beta_terms", "pilot.beta_terms_archive",
        "pilot.admin_pilots", "pilot.account_help"}]
    assert group == [
        "pilot.beta_accept", "pilot.pilot_data_terms",
        "pilot.beta_terms", "pilot.beta_terms_archive",
        "pilot.admin_pilots", "pilot.account_help",
    ]


def test_admin_pilots_refusal_and_round_trip(app_client):
    client, db = app_client
    assert client.get("/admin/pilots").status_code in (302, 404)
    resp = client.post(
        "/register",
        data={"username": "tester", "password": "password123"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert client.get("/admin/pilots").status_code == 404
    events.main(["set-admin", "--db", db, "--username", "tester"])
    page = client.get("/admin/pilots").get_data(as_text=True)
    assert "Active pilots (recorded, not churned): 0 of 10" in page
    dash = pilot_dashboard_routes.pilot_dashboard(db)
    assert dash["active"] == 0
    assert dash["milestone_active"] == 10
    assert dash["milestone_repeat"] == 3
