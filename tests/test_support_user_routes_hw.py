"""Track HW pins: user support views split from support_routes."""

import re
import subprocess
import sys

import pilot
import support_routes
import support_user_routes
from app import create_app

MOVED = ["support", "support_follow_up"]

USER_ROUTES = {
    ("/support", ("GET", "POST"), "pilot.support"),
    ("/support/<int:message_id>/follow-up", ("POST",),
     "pilot.support_follow_up"),
}


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(support_routes, name) is getattr(
            support_user_routes, name), name
        assert getattr(pilot, name) is getattr(
            support_user_routes, name), name


def test_leaf_imports_without_support_inbox():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; import support_user_routes; "
         "assert 'support_inbox' not in sys.modules"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_user_routes_exact_and_total_110(tmp_path):
    app = create_app(str(tmp_path / "hw.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert USER_ROUTES <= rules
    assert len(list(app.url_map.iter_rules())) == 110
    for _, _, endpoint in USER_ROUTES:
        assert app.view_functions[endpoint].__module__ == (
            "support_user_routes"), endpoint


def _csrf(client, path="/"):
    landing = client.get(path).get_data(as_text=True)
    return re.search(
        r'name="csrf_token"[^>]*value="([^"]+)"', landing).group(1)


def test_signed_out_refused_and_round_trip(tmp_path):
    app = create_app(str(tmp_path / "hw.db"))
    app.config["TESTING"] = True
    client = app.test_client()
    assert client.get("/support").status_code == 302
    assert client.post(
        "/support/1/follow-up",
        data={"csrf_token": _csrf(client), "body": "hi"},
    ).status_code == 302
    client.post("/register", data={
        "csrf_token": _csrf(client, "/register"),
        "username": "hwuser", "password": "hw-password-1",
        "accept_beta": "1", "accept_limits": "1"})
    page = client.get("/support")
    assert page.status_code == 200
    sent = client.post("/support", data={
        "csrf_token": _csrf(client, "/support"),
        "subject": "HW check", "body": "hello support"})
    assert sent.status_code == 302
    page = client.get("/support")
    assert b"HW check" in page.data
