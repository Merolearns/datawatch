"""Track D email plumbing: transport interface, optional verified email,
password reset, and email alerts. No real sends: the Resend HTTP layer
is faked, and the default log transport must never claim delivery."""

import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from test_app import make_orders_dataset

import mailer
import monitor
import store
from app import create_app

PASSWORD = "password123"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    for var in (
        "DATAWATCH_MAIL_TRANSPORT",
        "DATAWATCH_RESEND_API_KEY",
        "DATAWATCH_MAIL_FROM",
        "DATAWATCH_PUBLIC_ORIGIN",
        "DATAWATCH_BASE_URL",
        "DATAWATCH_MAIL_SYNC",
    ):
        monkeypatch.delenv(var, raising=False)
    app = create_app(db_path=str(tmp_path / "app.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def sent(monkeypatch):
    """Enable the resend transport with a fake HTTP layer. Returns the
    list of (url, payload, headers) calls."""
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append((url, payload, headers))
        return 200

    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key-not-real")
    monkeypatch.setenv("DATAWATCH_MAIL_FROM", "DataWatch <alerts@datawatch.example>")
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", "https://datawatch.example")
    monkeypatch.setenv("DATAWATCH_MAIL_SYNC", "1")
    monkeypatch.setattr(mailer, "_post_json", fake_post)
    return calls


def register(client, username="alice", email=None, password=PASSWORD):
    data = {"username": username, "password": password}
    if email is not None:
        data["email"] = email
    return client.post("/register", data=data)


def user(app, username="alice"):
    return store.get_user(app.config["DB_PATH"], username)


def token_from(calls, path):
    text = calls[-1][1]["text"]
    match = re.search(rf"https://datawatch\.example{path}/([A-Za-z0-9_-]+)", text)
    assert match, text
    return match.group(1)


def verify_alice(app, client, sent):
    """Register alice with email and complete verification."""
    assert register(client, email="alice@example.com").status_code == 302
    token = token_from(sent, "/verify-email")
    assert client.get(f"/verify-email/{token}").status_code == 200
    resp = client.post(f"/verify-email/{token}")
    assert b"Your email is verified" in resp.data
    assert user(app)["email_verified_at"]
    sent.clear()
    return token


# --- mailer unit behavior ----------------------------------------------------


def test_normalize_email():
    assert mailer.normalize_email("") == (None, None)
    assert mailer.normalize_email("  Alice@Example.COM ") == (
        "alice@example.com",
        None,
    )
    for bad in (
        "not-an-email",
        "a@b",
        "a b@example.com",
        "a@example.com, b@example.com",
        "Name <a@example.com>",
        "a..b@example.com",
        "a@example.com\r\nBcc: x@example.com",
        "x" * 65 + "@example.com",
    ):
        email, error = mailer.normalize_email(bad)
        assert email is None and error, bad


def test_log_transport_never_claims_delivery_or_logs_address(app, caplog):
    assert not mailer.is_enabled()
    with caplog.at_level(logging.INFO, logger="mailer"):
        delivered = mailer.send_now(
            "alice@example.com",
            "Verify",
            "link https://datawatch.example/verify-email/SECRETTOKEN",
            kind="verify",
        )
    assert delivered is False
    assert "recipient_domain=example.com" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert "SECRETTOKEN" not in caplog.text


def test_resend_transport_payload_and_failure_counting(sent, monkeypatch):
    assert mailer.is_enabled()
    assert mailer.send_now(
        "alice@example.com", "Hi\nthere", "body", kind="verify"
    )
    url, payload, headers = sent[-1]
    assert url == "https://api.resend.com/emails"
    assert payload["to"] == ["alice@example.com"]
    assert payload["subject"] == "Hi there"  # newline cannot reach a header
    assert headers["Authorization"] == "Bearer test-key-not-real"

    before = mailer.counters()["failed"]
    monkeypatch.setattr(mailer, "_post_json", lambda *a, **k: 500)
    assert mailer.send_now("alice@example.com", "Hi", "body") is False

    def boom(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr(mailer, "_post_json", boom)
    assert mailer.dispatch("alice@example.com", "Hi", "body") is False
    assert mailer.counters()["failed"] == before + 2


def test_enabled_requires_origin_and_key(sent, monkeypatch):
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN")
    assert not mailer.is_enabled()
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", "https://datawatch.example")
    monkeypatch.delenv("DATAWATCH_RESEND_API_KEY")
    assert not mailer.is_enabled()


# --- signup and account email --------------------------------------------------


def test_signup_email_optional_stored_unverified(app, client):
    assert register(client, email="Alice@Example.com").status_code == 302
    row = user(app)
    assert row["email"] == "alice@example.com"
    assert row["email_verified_at"] is None


def test_signup_invalid_and_duplicate_email_rejected(app, client):
    resp = register(client, email="not-an-email")
    assert resp.status_code == 200
    assert b"valid email" in resp.data
    assert register(client, email="alice@example.com").status_code == 302
    client.post("/logout")
    resp = register(client, username="bob", email="ALICE@example.com")
    assert resp.status_code == 200
    assert b"already in use" in resp.data


def test_account_email_saved_while_transport_disabled(app, client):
    register(client)
    resp = client.post(
        "/account/email",
        data={"email": "alice@example.com", "password": "wrong-password"},
    )
    assert resp.status_code == 400
    assert user(app)["email"] is None
    resp = client.post(
        "/account/email",
        data={"email": "alice@example.com", "password": PASSWORD},
    )
    assert b"Email sending is not enabled yet" in resp.data
    assert user(app)["email"] == "alice@example.com"
    page = client.get("/account")
    assert b"not verified" in page.data
    assert b"Email sending is not enabled yet" in page.data


def test_verification_flow_single_use_and_resend_invalidates(app, client, sent):
    register(client, email="alice@example.com")
    first = token_from(sent, "/verify-email")
    # Prefetching the link must not burn it.
    assert b"Verify my email" in client.get(f"/verify-email/{first}").data
    resp = client.post("/account/email/resend-verification")
    assert b"new verification link" in resp.data
    second = token_from(sent, "/verify-email")
    assert second != first
    resp = client.post(f"/verify-email/{first}")
    assert b"invalid, expired, or already used" in resp.data
    resp = client.post(f"/verify-email/{second}")
    assert b"Your email is verified" in resp.data
    resp = client.post(f"/verify-email/{second}")
    assert b"invalid, expired, or already used" in resp.data


def test_changing_email_resets_verification(app, client, sent):
    verify_alice(app, client, sent)
    resp = client.post(
        "/account/email",
        data={"email": "alice2@example.com", "password": PASSWORD},
    )
    assert b"verification link was sent" in resp.data
    row = user(app)
    assert row["email"] == "alice2@example.com"
    assert row["email_verified_at"] is None


def test_token_expiry_purpose_and_rate_cap(app, client):
    register(client, email="alice@example.com")
    db = app.config["DB_PATH"]
    uid = user(app)["id"]
    now = datetime.now(UTC)
    assert store.create_email_token(
        db, uid, "verify", "alice@example.com", "raw-token", now=now
    )
    assert store.peek_email_token(db, "raw-token", "reset", now=now) is None
    later = now + timedelta(minutes=31)
    assert store.peek_email_token(db, "raw-token", "verify", now=later) is None
    assert store.consume_email_token(db, "raw-token", "verify", now=later) is None
    for i in range(store.EMAIL_TOKEN_MAX_PER_HOUR - 1):
        assert store.create_email_token(
            db, uid, "verify", "alice@example.com", f"raw-{i}", now=now
        )
    assert not store.create_email_token(
        db, uid, "verify", "alice@example.com", "raw-over", now=now
    )


# --- password reset --------------------------------------------------------------


def test_reset_unavailable_while_transport_disabled(client):
    for resp in (
        client.get("/password-reset"),
        client.post("/password-reset", data={"email": "alice@example.com"}),
    ):
        assert b"not enabled yet" in resp.data
        assert b"github.com/Merolearns/datawatch/issues" in resp.data


def test_reset_request_enumeration_safe(app, client, sent):
    verify_alice(app, client, sent)
    client.post("/logout")
    # An unverified second account must not receive a reset link.
    register(client, username="bob", email="bob@example.com")
    sent.clear()
    client.post("/logout")
    bodies = []
    for email in (
        "alice@example.com",  # verified: mail sent
        "bob@example.com",  # unverified: no mail
        "nobody@example.com",  # unknown: no mail
        "not-an-email",  # malformed: no mail
    ):
        resp = client.post("/password-reset", data={"email": email})
        assert resp.status_code == 200
        bodies.append(resp.data)
    assert len(set(bodies)) == 1
    assert len(sent) == 1
    assert sent[0][1]["to"] == ["alice@example.com"]


def test_reset_flow_invalidates_sessions_and_token(app, client, sent):
    verify_alice(app, client, sent)
    other = app.test_client()
    assert (
        other.post(
            "/login", data={"username": "alice", "password": PASSWORD}
        ).status_code
        == 302
    )
    assert other.get("/account").status_code == 200
    client.post("/logout")
    client.post("/password-reset", data={"email": "alice@example.com"})
    token = token_from(sent, "/password-reset")
    assert b"Choose a new password" in client.get(f"/password-reset/{token}").data
    # A form mistake does not burn the token.
    resp = client.post(
        f"/password-reset/{token}",
        data={"new_password": "newpassword1", "confirm_password": "different1"},
    )
    assert resp.status_code == 400
    resp = client.post(
        f"/password-reset/{token}",
        data={"new_password": "newpassword1", "confirm_password": "newpassword1"},
    )
    assert resp.status_code == 302
    assert "/login" in resp.location
    # Token reuse and the old password both fail; the new one works.
    assert b"invalid, expired, or already used" in client.get(
        f"/password-reset/{token}"
    ).data
    resp = client.post(
        "/login", data={"username": "alice", "password": PASSWORD}
    )
    assert b"Wrong username or password" in resp.data
    resp = client.post(
        "/login", data={"username": "alice", "password": "newpassword1"}
    )
    assert resp.status_code == 302
    # The other pre-reset session is signed out.
    resp = other.get("/account")
    assert resp.status_code == 302
    assert "/login" in resp.location


# --- email alerts ------------------------------------------------------------------


def test_email_alert_opt_in_and_single_send(app, client, sent):
    verify_alice(app, client, sent)
    dataset_id = make_orders_dataset(client)
    client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"score_below": "100", "errors_above": ""},
    )
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"email_alerts": "on"},
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(app.config["DB_PATH"], int(dataset_id))
    assert settings["email_alerts"] == 1
    sent.clear()
    resp = client.post(f"/datasets/{dataset_id}/run", data={"sample": "dirty"})
    assert resp.status_code == 302
    alerts = [c for c in sent if c[1]["subject"].startswith("DataWatch alert:")]
    assert len(alerts) == 1
    assert alerts[0][1]["to"] == ["alice@example.com"]
    assert "Score:" in alerts[0][1]["text"]
    # Re-dispatch of the same alert cannot send twice.
    db = app.config["DB_PATH"]
    alert = store.list_alerts(db, user(app)["id"])[0]
    dataset = store.get_dataset(db, int(dataset_id))
    assert monitor.dispatch_email_alert(db, dataset, alert) is None
    assert len([c for c in sent if c[1]["subject"].startswith("DataWatch alert:")]) == 1


def test_email_alert_opt_in_blocked_until_verified_and_enabled(app, client):
    register(client, email="alice@example.com")
    dataset_id = make_orders_dataset(client)
    page = client.get(f"/datasets/{dataset_id}")
    assert b"Email sending is not enabled yet" in page.data
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"email_alerts": "on"},
    )
    assert resp.status_code == 400
    settings = store.get_dataset_settings(app.config["DB_PATH"], int(dataset_id))
    assert settings["email_alerts"] == 0


def test_export_and_privacy_cover_email(app, client):
    register(client, email="alice@example.com")
    export = client.get("/account/export").get_json()
    assert export["account"]["email"] == "alice@example.com"
    assert export["account"]["email_verified_at"] is None
    privacy = client.get("/privacy")
    assert b"Email sending is not enabled in production yet" in privacy.data
    assert b"email address and whether it is verified" in privacy.data


def test_partial_settings_upsert_and_claim_release(app, client, sent, monkeypatch):
    verify_alice(app, client, sent)
    dataset_id = int(make_orders_dataset(client))
    db = app.config["DB_PATH"]
    # Partial dicts from older callers must not violate NOT NULL.
    store.upsert_dataset_settings(db, dataset_id, {"source_url": None})
    assert store.get_dataset_settings(db, dataset_id)["email_alerts"] == 0
    store.upsert_dataset_settings(db, dataset_id, {"email_alerts": 1})
    alert_id = store.create_alert(db, dataset_id, None, "score_below", "Score fell")
    dataset = store.get_dataset(db, dataset_id)
    alert = {"id": alert_id, "message": "Score fell"}
    # A dropped send releases the claim so a retry can still deliver.
    real_dispatch = mailer.dispatch
    monkeypatch.setattr(mailer, "dispatch", lambda *a, **k: False)
    assert monitor.dispatch_email_alert(db, dataset, alert) is False
    monkeypatch.setattr(mailer, "dispatch", real_dispatch)
    sent.clear()
    assert monitor.dispatch_email_alert(db, dataset, alert) is True
    assert len(sent) == 1
