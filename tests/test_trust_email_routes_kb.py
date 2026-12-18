"""Track KB pins: account email/reset routes extracted from
trust_account_routes.py into trust_email_routes.py."""

import subprocess
import sys

import trust_account_routes
import trust_email_routes
from app import create_app

PASSWORD = "correct-horse-battery-42"


def test_register_identity():
    assert trust_account_routes.register_email_routes is trust_email_routes.register


def test_leaf_import_without_resident():
    code = (
        "import sys; import trust_email_routes; "
        "assert 'trust_account_routes' not in sys.modules; "
        "assert 'trust' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_email_routes_order_and_total(tmp_path):
    app = create_app(str(tmp_path / "kb.db"))
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    endpoints = [r.endpoint for r in rules]
    expected = [
        "account_delete",
        "account_email",
        "account_email_resend",
        "verify_email",
        "password_reset_request",
        "password_reset_confirm",
        "privacy",
    ]
    positions = [endpoints.index(e) for e in expected]
    assert positions == sorted(positions)
    by_endpoint = {r.endpoint: r for r in rules}
    assert by_endpoint["account_email"].rule == "/account/email"
    assert by_endpoint["verify_email"].rule == "/verify-email/<token>"
    assert by_endpoint["password_reset_confirm"].rule == "/password-reset/<token>"


def test_email_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(str(tmp_path / "kb.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    assert client.post("/account/email", data={}).status_code == 302
    resp = client.post(
        "/register", data={"username": "kbuser", "password": PASSWORD}
    )
    assert resp.status_code in (200, 302)
    wrong = client.post(
        "/account/email",
        data={"password": "wrong-password-42", "email": "kb@example.com"},
    )
    assert wrong.status_code == 400
    assert b"Email was not changed" in wrong.data
    saved = client.post(
        "/account/email",
        data={"password": PASSWORD, "email": "kb@example.com"},
    )
    assert saved.status_code == 200
    assert b"Email saved" in saved.data
    bad_link = client.get("/verify-email/not-a-real-token")
    assert bad_link.status_code == 200
    assert b"invalid, expired, or already used" in bad_link.data
    reset = client.get("/password-reset")
    assert reset.status_code == 200
