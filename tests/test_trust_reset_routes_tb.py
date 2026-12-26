"""Track TB pins: the password reset routes moved from
trust_email_routes.py into trust_reset_routes.py. The resident keeps
the account email and verification routes and calls the leaf register
at the exact original position, so the route map is unchanged.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import re

import auth
import mailer
import store
import trust_account_routes
import trust_email_routes
import trust_reset_routes
from app import create_app


def _app(tmp_path):
    return create_app(db_path=str(tmp_path / "tb.db"))


def _routes(app):
    return [
        (rule.rule, rule.endpoint, ",".join(sorted(rule.methods)))
        for rule in app.url_map.iter_rules()
    ]


def _enable_mail(monkeypatch):
    sent = []
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv("DATAWATCH_MAIL_FROM", "DataWatch <no-reply@example.com>")
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", "https://example.com")
    monkeypatch.setattr(
        mailer,
        "dispatch",
        lambda to, subject, body, kind=None: sent.append((to, subject, body, kind))
        or True,
    )
    return sent


def _csrf(client, path):
    page = client.get(path)
    match = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
    assert match, path
    return match.group(1).decode()


def _post_form(client, path, data):
    payload = dict(data)
    payload["csrf_token"] = _csrf(client, path)
    return client.post(path, data=payload)


def _verified_user(db_path, username="resetuser", email="reset@example.com"):
    store.init_db(db_path)
    user_id = store.create_user(
        db_path, username, auth.hash_password("old-password-1"), email=email
    )
    assert store.mark_email_verified(db_path, user_id, email)
    return user_id


def test_register_reexport_identity():
    assert trust_email_routes.register_reset_routes is trust_reset_routes.register
    assert trust_email_routes.trust_reset_routes is trust_reset_routes


def test_resident_register_identity_unchanged():
    assert trust_account_routes.register_email_routes is trust_email_routes.register


def test_leaf_isolation_subprocess(tmp_path):
    code = (
        "import sys; import trust_reset_routes; "
        "sys.exit(1 if 'trust_email_routes' in sys.modules "
        "or 'trust_account_routes' in sys.modules else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True,
    )
    assert result.returncode == 0


def test_register_pickles_by_leaf_path():
    blob = pickle.dumps(trust_reset_routes.register, protocol=2)
    assert pickle.loads(blob) is trust_reset_routes.register
    assert trust_reset_routes.register.__module__ == "trust_reset_routes"


def test_route_map_total_and_email_routes(tmp_path):
    routes = _routes(_app(tmp_path))
    assert len(routes) == 110
    wanted = [
        ("/account/email", "account_email", "OPTIONS,POST"),
        (
            "/account/email/resend-verification",
            "account_email_resend",
            "OPTIONS,POST",
        ),
        ("/verify-email/<token>", "verify_email", "GET,HEAD,OPTIONS,POST"),
        ("/password-reset", "password_reset_request", "GET,HEAD,OPTIONS,POST"),
        (
            "/password-reset/<token>",
            "password_reset_confirm",
            "GET,HEAD,OPTIONS,POST",
        ),
    ]
    positions = [routes.index(entry) for entry in wanted]
    assert positions == sorted(positions)


def test_reset_unavailable_when_mail_disabled(tmp_path):
    client = _app(tmp_path).test_client()
    response = client.get("/password-reset")
    assert response.status_code == 200
    assert b"Password reset by email is not enabled yet" in response.data


def test_reset_request_enumeration_safe(tmp_path, monkeypatch):
    app = _app(tmp_path)
    db_path = app.config["DB_PATH"]
    _verified_user(db_path)
    sent = _enable_mail(monkeypatch)
    client = app.test_client()
    known = _post_form(client, "/password-reset", {"email": "reset@example.com"})
    unknown = _post_form(client, "/password-reset", {"email": "ghost@example.com"})
    malformed = _post_form(client, "/password-reset", {"email": "not-an-email"})
    assert known.status_code == unknown.status_code == malformed.status_code == 200
    assert known.data == unknown.data == malformed.data
    assert b"If an account with that verified email exists" in known.data
    assert len(sent) == 1
    assert sent[0][0] == "reset@example.com"
    assert sent[0][3] == "reset"


def test_reset_confirm_round_trip(tmp_path, monkeypatch):
    app = _app(tmp_path)
    db_path = app.config["DB_PATH"]
    user_id = _verified_user(db_path)
    sent = _enable_mail(monkeypatch)
    client = app.test_client()
    _post_form(client, "/password-reset", {"email": "reset@example.com"})
    link = sent[0][2].split("/password-reset/")[1].split()[0]
    form = client.get(f"/password-reset/{link}")
    assert form.status_code == 200
    mismatch = _post_form(
        client,
        f"/password-reset/{link}",
        {"new_password": "new-password-2", "confirm_password": "different-2"},
    )
    assert mismatch.status_code == 400
    assert store.peek_email_token(db_path, link, "reset") is not None
    short = _post_form(
        client,
        f"/password-reset/{link}",
        {"new_password": "short", "confirm_password": "short"},
    )
    assert short.status_code == 400
    assert store.peek_email_token(db_path, link, "reset") is not None
    done = _post_form(
        client,
        f"/password-reset/{link}",
        {"new_password": "new-password-2", "confirm_password": "new-password-2"},
    )
    assert done.status_code == 302
    assert done.headers["Location"].endswith("/login")
    assert store.peek_email_token(db_path, link, "reset") is None
    user = store.get_user_by_id(db_path, user_id)
    assert auth.verify_password("new-password-2", user["password_hash"])
    assert not auth.verify_password("old-password-1", user["password_hash"])


def test_reset_confirm_invalid_token(tmp_path, monkeypatch):
    app = _app(tmp_path)
    _enable_mail(monkeypatch)
    client = app.test_client()
    response = client.get("/password-reset/no-such-token")
    assert response.status_code == 200
    assert b"This reset link is invalid, expired, or already used." in response.data


def test_verify_route_still_resident(tmp_path):
    client = _app(tmp_path).test_client()
    response = client.get("/verify-email/no-such-token")
    assert response.status_code == 200
    assert (
        b"This verification link is invalid, expired, or already used."
        in response.data
    )
