"""Track JT pins: save-as-contract group lives in checker_save_routes."""

import subprocess
import sys

import pytest
from flask import session

import checker
import checker_routes
import checker_save_routes
from app import create_app

NAMES = ["claim_pending_contract", "_create_dataset", "_form_page", "save"]


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def test_identity_across_leaf_routes_and_checker():
    for name in NAMES:
        assert getattr(checker_save_routes, name) is getattr(
            checker_routes, name
        ), name
        assert getattr(checker, name) is getattr(checker_save_routes, name), name
    assert checker_routes.register_save_routes is checker_save_routes.register


def test_leaf_imports_without_checker_or_routes():
    code = (
        "import sys; import checker_save_routes; "
        "assert 'checker' not in sys.modules; "
        "assert 'checker_routes' not in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "ok"


def test_save_route_exact_and_total_110(client):
    rules = list(client.application.url_map.iter_rules())
    assert len(rules) == 110
    save_rules = [r for r in rules if r.endpoint == "checker.save"]
    assert len(save_rules) == 1
    assert save_rules[0].rule == "/check/save"
    assert save_rules[0].methods - {"HEAD", "OPTIONS"} == {"POST"}
    endpoints = [r.endpoint for r in rules]
    assert endpoints.index("checker.save") == (
        endpoints.index("checker.example_sample") + 1
    )


def test_save_and_claim_round_trip(app, client):
    assert client.get("/check").status_code == 200
    bad = client.post("/check/save", data={"contract": "not json"})
    assert bad.location.endswith("/check")
    resp = client.post(
        "/check/save", data={"template": "ad-spend-export", "contract": "{}"}
    )
    assert resp.status_code == 302
    assert resp.location.endswith("/register")
    with client.session_transaction() as sess:
        assert isinstance(sess.get("pending_contract_token"), str)
    with app.test_request_context():
        assert checker_save_routes.claim_pending_contract(
            app.config["DB_PATH"], 1
        ) is None
        assert "pending_contract_token" not in session
