"""Track SS pins: the account export route moved from
trust_account_routes.py into trust_account_export_routes.py."""

import json
import os
import pickle
import subprocess
import sys

import pytest

import auth
import store
import trust
import trust_account_export_routes
import trust_account_routes
import trust_email_routes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_register_reexport_identity():
    assert (
        trust_account_routes.register_account_export_routes
        is trust_account_export_routes.register
    )


def test_register_chain_identity_unchanged():
    assert trust.register_account_routes is trust_account_routes.register
    assert (
        trust_account_routes.register_email_routes
        is trust_email_routes.register
    )


def test_leaf_register_module_home():
    assert (
        trust_account_export_routes.register.__module__
        == "trust_account_export_routes"
    )
    assert (
        trust_account_routes.register.__module__ == "trust_account_routes"
    )


def test_leaf_isolation_subprocess():
    code = (
        "import trust_account_export_routes; "
        "assert 'trust_account_routes' not in sys.modules; "
        "assert 'trust' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", "import sys; " + code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path_round_trip():
    blob = pickle.dumps(trust_account_export_routes.register, protocol=2)
    assert pickle.loads(blob) is trust_account_export_routes.register
    blob = pickle.dumps(
        trust_account_routes.register_account_export_routes, protocol=2
    )
    assert pickle.loads(blob) is trust_account_export_routes.register


@pytest.fixture()
def client(tmp_path):
    from app import create_app

    db_path = str(tmp_path / "ss.db")
    app = create_app(db_path)
    app.config["WTF_CSRF_ENABLED"] = False
    store.init_db(db_path)
    store.create_user(db_path, "ss_user", auth.hash_password("ss-password-1"))
    test_client = app.test_client()
    test_client.post(
        "/login", data={"username": "ss_user", "password": "ss-password-1"}
    )
    return test_client


def test_route_map_total_and_export_position(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "ss-map.db"))
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    paths = [rule.rule for rule in rules]
    idx = paths.index("/account/export")
    rule = rules[idx]
    assert rule.endpoint == "account_export"
    assert rule.methods - {"HEAD", "OPTIONS"} == {"GET"}
    assert paths[idx - 1] == "/account/guard-notice/dismiss"
    assert paths[idx + 1] == "/account/delete"


def test_export_round_trip_full(client):
    response = client.get("/account/export")
    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert (
        response.headers["Content-Disposition"]
        == 'attachment; filename="datawatch-export.json"'
    )
    assert response.headers["Cache-Control"] == "no-store"
    data = json.loads(response.get_data(as_text=True))
    assert isinstance(data, dict)


def test_export_requires_login(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "ss-anon.db"))
    response = app.test_client().get("/account/export")
    assert response.status_code in (301, 302)
    assert "/login" in response.headers["Location"]


def test_export_ranged_suffix(client):
    response = client.get("/account/export?since=2026-01-01")
    assert response.status_code == 200
    assert (
        response.headers["Content-Disposition"]
        == 'attachment; filename="datawatch-export-ranged.json"'
    )


def test_export_bad_since_400(client):
    response = client.get("/account/export?since=not-a-date")
    assert response.status_code == 400
    assert response.get_data(as_text=True) == (
        "The since date is not a valid date. Use YYYY-MM-DD."
    )


def test_export_since_after_until_400(client):
    response = client.get(
        "/account/export?since=2026-02-01&until=2026-01-01"
    )
    assert response.status_code == 400
    assert response.get_data(as_text=True) == (
        "The since date is after the until date."
    )


def test_export_unknown_parameter_400(client):
    response = client.get("/account/export?bogus=1")
    assert response.status_code == 400
    assert response.get_data(as_text=True) == (
        "Unknown export parameter: bogus."
    )


def test_export_bad_page_400(client):
    response = client.get("/account/export?runs_page=0")
    assert response.status_code == 400
    assert response.get_data(as_text=True) == (
        "The runs_page value must be a whole number from 1."
    )


def test_export_unowned_dataset_400(client):
    response = client.get("/account/export?dataset_id=999999")
    assert response.status_code == 400
    assert response.get_data(as_text=True) == (
        "That dataset does not exist in your account."
    )
