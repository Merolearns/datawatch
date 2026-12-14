import logging

import pytest

from app import LoginRateLimiter, create_app


PASSWORD = "password123"


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(app):
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client()


def register(client, username="tester"):
    response = client.post(
        "/register", data={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 302
    return response


def login(client, username="tester", password=PASSWORD):
    return client.post("/login", data={"username": username, "password": password})


def fail_login(client, username="tester"):
    response = login(client, username, "wrongpass")
    assert response.status_code == 200
    assert b"Wrong username or password." in response.data


def test_session_cookie_flags(app, client):
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    cookie = register(client).headers["Set-Cookie"].split("; ")
    assert {"Secure", "HttpOnly", "SameSite=Lax"}.issubset(cookie)


def test_login_requires_csrf_token(app):
    assert login(app.test_client()).status_code == 400


def test_sixth_attempt_is_locked(app, client, caplog):
    register(client)
    client.post("/logout")
    register(client, "another")
    client.post("/logout")

    with caplog.at_level(logging.INFO, logger=app.logger.name):
        for _ in range(5):
            fail_login(client)
        response = login(client)
        assert response.status_code == 429
        assert b"Too many failed login attempts. Try again in 15 minutes." in response.data

        # Logged-out root is the public landing page (T1), not the
        # dashboard: the locked-out user must not reach account pages.
        dashboard = client.get("/")
        assert dashboard.status_code == 200
        assert b"New dataset" not in dashboard.data

        assert login(client, "another").status_code == 302
        assert client.get("/").status_code == 200

    assert [
        record.getMessage() for record in caplog.records if record.name == app.logger.name
    ] == ["event=login_failed"] * 5 + ["event=login_rate_limited", "event=login_success"]


def test_username_variants_share_limit(client):
    register(client)
    client.post("/logout")
    for username in ("Tester", " tester ", "TESTER", "Tester", " tester "):
        fail_login(client, username)
    assert login(client, "TESTER").status_code == 429


def test_success_resets_failures(client):
    register(client)
    client.post("/logout")
    for _ in range(2):
        for _ in range(4):
            fail_login(client)
        assert login(client).status_code == 302
        assert client.get("/").status_code == 200
        client.post("/logout")


def test_limiter_expiration_and_reset():
    limiter = LoginRateLimiter()
    for now in range(5):
        limiter.record_failure("tester", now=now)
    assert limiter.is_locked("tester", now=100)
    assert not limiter.is_locked("tester", now=1000)

    for now in range(1000, 1005):
        limiter.record_failure("tester", now=now)
    assert limiter.is_locked("tester", now=1005)
    limiter.reset("tester")
    assert not limiter.is_locked("tester", now=1005)


def test_limiter_caps_tracked_usernames_and_deque():
    limiter = LoginRateLimiter(max_tracked=3)
    for index in range(10):
        limiter.record_failure(f"user{index}", now=index)
    assert len(limiter._failures) == 3
    assert "user9" in limiter._failures
    assert "user0" not in limiter._failures

    for now in range(20, 30):
        limiter.record_failure("user9", now=now)
    assert len(limiter._failures["user9"]) == 5
    assert limiter.is_locked("user9", now=29)
    # Failures recorded while locked do not extend the lock.
    assert not limiter.is_locked("user9", now=920)
