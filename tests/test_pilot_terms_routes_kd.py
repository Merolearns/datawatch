"""Track KD pins: beta terms pages live in pilot_terms_routes.

The terms constants, archive metadata, acceptance
fingerprint, and the pilot data terms, beta terms, and
archived terms pages moved verbatim from pilot.py. These
pins prove identity across the re-export, leaf import
without pilot or app, the exact routes with total 110 and
registration order, and a terms page round trip.
"""

import subprocess
import sys

import pytest

import pilot
import pilot_terms_routes
from app import create_app

MOVED = [
    "BETA_TERMS_VERSION",
    "BETA_GATE_CUTOFF",
    "GRANDFATHER_DEADLINE",
    "BETA_TERMS_ARCHIVE",
    "BETA_TERMS_LEGACY_HASH",
    "BETA_TERMS_LEGACY_HASHES",
    "_terms_hash",
    "beta_terms_archive_info",
    "pilot_data_terms",
    "beta_terms",
    "beta_terms_archive",
]


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "kd.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def test_identity_across_reexport():
    for name in MOVED:
        assert getattr(pilot, name) is getattr(
            pilot_terms_routes, name), name
    assert pilot.BETA_TERMS_VERSION == 2
    assert pilot.GRANDFATHER_DEADLINE == "2027-01-15"


def test_leaf_imports_without_pilot_or_app():
    code = (
        "import sys; import pilot_terms_routes; "
        "assert 'pilot' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_exact_routes_total_and_order(tmp_path):
    app = create_app(db_path=str(tmp_path / "kd.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/pilot-data-terms", ("GET",),
            "pilot.pilot_data_terms") in rules
    assert ("/beta-terms", ("GET",), "pilot.beta_terms") in rules
    assert ("/beta-terms/v<int:version>", ("GET",),
            "pilot.beta_terms_archive") in rules
    assert len(rules) == 110
    for endpoint in ("pilot.pilot_data_terms", "pilot.beta_terms",
                     "pilot.beta_terms_archive"):
        view = app.view_functions[endpoint]
        assert view.__module__ == "pilot_terms_routes"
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


def test_terms_pages_round_trip(app_client):
    client, _db = app_client
    for path in ("/pilot-data-terms", "/beta-terms",
                 "/beta-terms/v1", "/beta-terms/v2"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers["X-Robots-Tag"] == \
            "noindex, nofollow", path
    assert client.get("/beta-terms/v99").status_code == 404
    info = pilot_terms_routes.beta_terms_archive_info(2)
    assert info["is_current"] is True
    assert info["hash"] == pilot_terms_routes._terms_hash()
    assert pilot_terms_routes.beta_terms_archive_info(99) is None
