"""Track FB pins: auth routes live in auth_routes.

Before the extraction register, login, and logout (with the
signup gate and the login rate limiter) sat inside app.py.
These pins prove the move to auth_routes.py preserved the
route map exactly: same URLs, methods, and bare endpoint
names, same total rule count as the pre-extraction baseline
(110), views really from auth_routes, the limiter re-exported
by app is the identical class, per-app limiter and signup
state in app.extensions, and a register, logout, login round
trip through the moved views.
"""

import app as app_module
import auth_routes
from app import create_app

AUTH_ROUTES = {
    ("/register", ("GET", "POST"), "register"),
    ("/login", ("GET", "POST"), "login"),
    ("/logout", ("POST",), "logout"),
}


def _rules(app):
    return {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }


def test_auth_routes_exact(tmp_path):
    app = create_app(db_path=str(tmp_path / "fb.db"))
    assert AUTH_ROUTES <= _rules(app)


def test_no_prefixed_endpoints_and_total_110(tmp_path):
    app = create_app(db_path=str(tmp_path / "fb.db"))
    rules = _rules(app)
    assert len(rules) == 110
    assert not any(
        endpoint.startswith("auth_routes.")
        for _, _, endpoint in rules)


def test_views_live_in_auth_routes(tmp_path):
    app = create_app(db_path=str(tmp_path / "fb.db"))
    for _, _, endpoint in AUTH_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "auth_routes"


def test_limiter_identity_and_per_app_state(tmp_path):
    assert app_module.LoginRateLimiter is (
        auth_routes.LoginRateLimiter)
    app = create_app(db_path=str(tmp_path / "fb.db"))
    limiters = app.extensions["login_limiters"]
    assert set(limiters) == {"pair", "ip", "account"}
    assert limiters["pair"]._limit == 5
    assert limiters["ip"]._limit == 30
    assert limiters["account"]._limit == 100
    assert app.extensions["signup_gate"] == {
        "active": 0, "times": app.extensions["signup_gate"]["times"]}
    other = create_app(db_path=str(tmp_path / "fb2.db"))
    assert other.extensions["login_limiters"]["pair"] is not (
        limiters["pair"])


def test_auth_rule_order_and_round_trip(tmp_path):
    # Unsorted registration order: the auth group sits between
    # contract import and the builder group, in the original
    # sequence.
    app = create_app(db_path=str(tmp_path / "fb.db"))
    endpoints = [rule.endpoint
                 for rule in app.url_map.iter_rules()]
    auth = [endpoint for endpoint in endpoints
            if endpoint in {route[2] for route in AUTH_ROUTES}]
    assert auth == ["register", "login", "logout"]
    assert endpoints.index("dataset_contract_import") < (
        endpoints.index("register"))
    assert endpoints.index("logout") < endpoints.index(
        "dataset_infer")
    # Round trip through the moved views.
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    response = client.post("/register", data={
        "username": "fbuser",
        "password": "correct horse battery",
        "accept_beta": "1",
        "accept_limits": "1",
    })
    assert response.status_code == 302
    assert client.post("/logout").status_code == 302
    response = client.post("/login", data={
        "username": "fbuser",
        "password": "correct horse battery",
    })
    assert response.status_code == 302
    assert "/login" not in response.headers["Location"]
    assert app.extensions["signup_gate"]["active"] == 0
    # Gate state persists across requests and clients: fill
    # the hourly window, a fresh client is refused (review).
    import time as _time
    gate = app.extensions["signup_gate"]
    gate["times"].extend([_time.monotonic()] * 120)
    other_client = app.test_client()
    response = other_client.post("/register", data={
        "username": "fbuser2",
        "password": "correct horse battery",
        "accept_beta": "1",
        "accept_limits": "1",
    })
    assert response.status_code == 429
    # Double registration refuses without resetting state.
    limiters_before = app.extensions["login_limiters"]
    try:
        auth_routes.register(app)
        raise AssertionError("second register must refuse")
    except RuntimeError:
        pass
    assert app.extensions["login_limiters"] is limiters_before
    assert app.extensions["signup_gate"] is gate
