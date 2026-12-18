"""Track KC: account page and API key views extracted.

ingest_account re-exports every moved name identically and
registers the views in the original position, so endpoint
names, URLs, and methods are unchanged. The leaf never imports
ingest_account or recurring and is canonical for patching
MAX_ACTIVE_KEYS and the account views.
"""

import re
import subprocess
import sys

import account_page_routes
import ingest_account
import recurring
from app import create_app

MOVED = (
    "MAX_ACTIVE_KEYS", "render_account_page", "_account_page",
    "account", "create_api_key", "revoke_api_key",
)


def test_moved_names_reexport_identically():
    for name in MOVED:
        assert getattr(ingest_account, name) is getattr(
            account_page_routes, name), name
        assert getattr(recurring, name) is getattr(
            account_page_routes, name), name
    assert account_page_routes.MAX_ACTIVE_KEYS == 10
    assert account_page_routes._account_page is (
        account_page_routes.render_account_page)


def test_leaf_imports_without_ingest_account_or_recurring():
    code = (
        "import sys, account_page_routes; "
        "assert 'ingest_account' not in sys.modules; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_account_routes_registered_unchanged(tmp_path):
    app = create_app(db_path=str(tmp_path / "kc.db"))
    rules = list(app.url_map.iter_rules())
    by_endpoint = {rule.endpoint: rule for rule in rules}
    expected = {
        "recurring.account": ("/account", {"GET"}),
        "recurring.create_api_key":
            ("/account/api-keys", {"POST"}),
        "recurring.revoke_api_key":
            ("/account/api-keys/<int:key_id>/revoke", {"POST"}),
    }
    for endpoint, (path, methods) in expected.items():
        rule = by_endpoint[endpoint]
        assert rule.rule == path, endpoint
        assert methods <= rule.methods, endpoint
    assert len(rules) == 110


def test_account_key_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(db_path=str(tmp_path / "kc.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    assert client.get("/account").status_code == 302
    client.post(
        "/register",
        data={"username": "owner", "password": "password123"})
    resp = client.get("/account")
    assert resp.status_code == 200
    resp = client.post("/account/api-keys", data={"name": "agent"})
    assert resp.status_code == 200
    assert b"dw_live_" in resp.data
    resp = client.post("/account/api-keys", data={"name": ""})
    assert resp.status_code == 400
    assert b"Give the key a name" in resp.data
    resp = client.post("/account/api-keys/999/revoke")
    assert resp.status_code == 404
    page = client.get("/account").data.decode()
    key_id = re.search(r"/account/api-keys/(\d+)/revoke", page).group(1)
    resp = client.post(f"/account/api-keys/{key_id}/revoke")
    assert resp.status_code == 302
