"""Track PH pins: registration body lives in auth_register.

The signup gate view body and _register_user moved verbatim from
auth_routes into the auth_register leaf. auth_routes keeps a thin
register_view wrapper (the registered view keeps auth_routes as
its module home) and re-exports _register_user identically.
"""

import pickle
import subprocess
import sys

import auth_register
import auth_routes
from app import create_app

PASSWORD = "correct horse battery"


def _app(tmp_path):
    app = create_app(str(tmp_path / "ph.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app


def test_register_user_identity_across_modules():
    assert auth_routes._register_user is auth_register._register_user


def test_leaf_does_not_import_auth_routes():
    code = (
        "import sys; import auth_register; "
        "assert 'auth_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=".",
    )
    assert result.returncode == 0, result.stderr


def test_wrapper_keeps_auth_routes_home():
    assert auth_routes.register_view.__module__ == "auth_routes"
    assert auth_routes.register_view.__name__ == "register_view"
    assert auth_register.register_view.__module__ == "auth_register"


def test_pickle_paths_resolve():
    payload = pickle.dumps(auth_register._register_user)
    assert pickle.loads(payload) is auth_register._register_user
    # A pickle written before the move names auth_routes; it still
    # resolves because auth_routes re-exports the identical function.
    old = b"\x80\x02cauth_routes\n_register_user\n."
    assert pickle.loads(old) is auth_register._register_user


def test_route_total_and_auth_endpoints(tmp_path):
    app = _app(tmp_path)
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    by_endpoint = {rule.endpoint: rule for rule in rules}
    assert by_endpoint["register"].rule == "/register"
    assert by_endpoint["register"].methods >= {"GET", "POST"}
    assert by_endpoint["login"].rule == "/login"
    assert by_endpoint["login"].methods >= {"GET", "POST"}
    assert by_endpoint["logout"].rule == "/logout"
    assert by_endpoint["logout"].methods == {"POST", "OPTIONS"}
    for endpoint in ("register", "login", "logout"):
        view = app.view_functions[endpoint]
        assert view.__module__ == "auth_routes", endpoint


def test_register_login_logout_round_trip(tmp_path):
    app = _app(tmp_path)
    client = app.test_client()
    response = client.post("/register", data={
        "username": "ph_roundtrip",
        "password": PASSWORD,
        "accept_beta": "1",
        "accept_limits": "1",
    })
    assert response.status_code == 302
    # Signed in by registration: logout is POST-only.
    assert client.get("/logout").status_code == 405
    assert client.post("/logout").status_code == 302
    # Wrong password is refused with the generic error.
    response = client.post("/login", data={
        "username": "ph_roundtrip", "password": "wrong password",
    })
    assert response.status_code == 200
    assert b"Wrong username or password." in response.data
    # Correct credentials sign back in.
    response = client.post("/login", data={
        "username": "ph_roundtrip", "password": PASSWORD,
    })
    assert response.status_code == 302


def test_register_validation_errors_stay(tmp_path):
    app = _app(tmp_path)
    client = app.test_client()
    response = client.post("/register", data={
        "username": "ab", "password": PASSWORD,
    })
    assert response.status_code == 200
    assert b"Normalized username must be 3 to 64 characters." in response.data
    response = client.post("/register", data={
        "username": "ph_valid_name", "password": "short",
    })
    assert response.status_code == 200
    assert b"New password must be at least 8 characters" in response.data


def test_signup_gate_state_lives_in_extensions(tmp_path):
    app = _app(tmp_path)
    assert app.extensions["signup_gate"]["active"] == 0
    assert "signup_lock" in app.extensions
    assert set(app.extensions["login_limiters"]) == {"pair", "ip", "account"}
    # A second registration on a live app still refuses, so the
    # throttling state is never reset under a running app.
    try:
        auth_routes.register(app)
    except RuntimeError:
        pass
    else:
        raise AssertionError("second register() must refuse")
