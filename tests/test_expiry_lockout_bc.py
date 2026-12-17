"""Track BC: true expiry and lockout keyboard paths.

The harness now proves what cookie clearing could not: a
password changed in a second session invalidates this
browser's session server-side (cookie intact) and the
builder draft restores after re-login; a different user on
the same browser is not offered the draft; the 48-hour
draft boundary holds on both sides; a stale-CSRF submit
lands on a focused expired-form page and recovers through
the draft; five wrong passwords lock the account with a
focused message and a reachable reset link. Reverse
traversal also covers login and dataset. These
deterministic tests pin the classifiers and the product
surfaces the scripts depend on.
"""

import importlib.util
import re

import pytest

from app import create_app

PASSWORD = "password123"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    return app


def _harness():
    spec = importlib.util.spec_from_file_location(
        "rendered_proof", "scripts/rendered_proof.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _csrf(html):
    return re.search(
        r'name="csrf_token" value="([^"]+)"', html).group(1)


def _register(client, username="bc-owner"):
    html = client.get("/register").get_data(as_text=True)
    response = client.post("/register", data={
        "username": username, "password": PASSWORD,
        "csrf_token": _csrf(html)})
    assert response.status_code == 302
    return response


def test_recovery_steps_cover_true_expiry_and_lockout():
    module = _harness()
    for name in (
            "draft-before-invalidation",
            "true-session-invalidated",
            "relogin-after-invalidation",
            "restore-after-invalidation",
            "different-user-no-draft",
            "owner-draft-still-offered",
            "draft-inside-48h", "draft-past-48h-discarded",
            "stale-csrf-message", "stale-csrf-recovery",
            "login-lockout-message", "lockout-reset-link",
            "lockout-other-account-signs-in"):
        assert name in module.RECOVERY_STEPS, name
    recovery = {"steps": [
        {"name": name, "ok": True, "detail": "ok", "focus": None}
        for name in module.RECOVERY_STEPS
        if name != "true-session-invalidated"]}
    assert module.recovery_defects(recovery) == [
        "keyboard recovery: step "
        "true-session-invalidated never ran"]


def test_reverse_traversal_covers_login_and_dataset():
    module = _harness()
    assert module.REVERSE_PAGES == [
        "builder", "run", "login", "dataset"]
    pages = {page["name"]: page
             for page in module.page_inventory(1, 2, "tok", "exp")}
    assert pages["login"]["path"] == "/login"
    assert "login" in module.TAB_STOP_BOUNDS


def test_password_change_elsewhere_invalidates_session(app):
    """True server-side invalidation: the first client's
    cookie is untouched, yet its next builder request is
    rejected after the second client changes the password."""
    first = app.test_client()
    _register(first)
    assert first.get("/datasets/new").status_code == 200
    cookie_before = first.get_cookie("session").value

    second = app.test_client()
    html = second.get("/login").get_data(as_text=True)
    assert second.post("/login", data={
        "username": "bc-owner", "password": PASSWORD,
        "csrf_token": _csrf(html)}).status_code == 302
    html = second.get("/account").get_data(as_text=True)
    response = second.post("/account/password", data={
        "current_password": PASSWORD,
        "new_password": PASSWORD + "-rotated",
        "confirm_password": PASSWORD + "-rotated",
        "csrf_token": _csrf(html)})
    assert response.status_code == 200
    assert b"Password changed" in response.data

    assert first.get_cookie("session").value == cookie_before
    response = first.get("/datasets/new")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert "next=/datasets/new" in response.headers["Location"]


def test_stale_csrf_gets_focused_expired_form_page(app):
    client = app.test_client()
    _register(client)
    response = client.post("/datasets/new", data={
        "dataset_name": "Stale form draft",
        "csrf_token": "stale-token-proof"})
    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "That form has expired" in body
    assert "nothing changed" in body
    assert "Return to your datasets" in body
    assert "builder draft" in body
    assert 'id="error-heading" tabindex="-1"' in body
    assert 'data-autofocus="1"' in body
    assert "skip-link" in body
    assert "Go to the home page" in body
    # Draft survives the rejected submit: clearing happens
    # only on the success marker, never on submit click.
    draft_js = open("static/builder-draft.js").read()
    assert "builder_saved" not in draft_js
    assert "localStorage.removeItem(KEY)" in draft_js  # discard/expiry
    submit_block = draft_js.split('addEventListener("submit"')[1]
    assert "localStorage.removeItem" not in \
        submit_block.split("});")[0]
    # The bare framework page is gone.
    assert "<title>400 Bad Request</title>" not in body


def test_generic_400_gets_friendly_error_page(app):
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    response = client.post(
        "/measurement/download", json={"kind": "bogus"})
    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "That request was not valid" in body
    assert 'id="error-heading" tabindex="-1"' in body
    # Plain not-found keeps normal tab order: no autofocus.
    not_found = client.get("/no-such-page-bc")
    assert not_found.status_code == 404
    assert 'data-autofocus="1"' not in \
        not_found.get_data(as_text=True)


def test_error_heading_takes_focus():
    app_js = open("static/app.js").read()
    assert 'getElementById("error-heading")' in app_js
    assert "heading.focus()" in app_js
    error = open("templates/error.html").read()
    assert '<h1 id="error-heading" tabindex="-1"' in error
    assert "data-autofocus" in error


def test_draft_is_bound_to_user_and_48_hours():
    script = open("static/builder-draft.js").read()
    # Key includes the signed-in username, so another user
    # on this browser is never offered the draft.
    assert 'form.getAttribute("data-draft-user")' in script
    assert '"datawatch-builder-draft:"' in script
    # Both sides of the boundary live in one comparison:
    # offered at or under 48 hours, deleted past it.
    assert "age <= 48 * 3600 * 1000" in script
    builder = open("templates/dataset_new.html").read()
    assert 'data-draft-user="{{ session.username' in builder


def test_lockout_message_and_reset_link_surfaces():
    auth = open("templates/auth.html").read()
    assert 'id="error-summary"' in auth
    assert 'href="/password-reset"' in auth
    assert "Forgot your password?" in auth
    app_py = open("auth_routes.py").read()
    assert "Too many failed login attempts. Try again in 15 minutes." \
        in app_py


def test_driver_wires_bc_scripts():
    driver = open("scripts/rendered_proof_driver.js").read()
    for marker in (
            "rotatePasswordElsewhere", "Network.getCookies",
            "cookie intact", "different-user-no-draft",
            "draft-inside-48h", "draft-past-48h-discarded",
            "stale-token-proof", "stale-csrf-recovery",
            "login-lockout-message", "lockoutUsername",
            "config.lockoutUsername",
            'section[aria-label="Unsaved builder draft"]',
            '"builder", "run", "login", "dataset"'):
        assert marker in driver, marker
    harness = open("scripts/rendered_proof.py").read()
    for marker in (
            "proof-lockout", '"lockoutUsername"',
            "true server-side invalidation",
            "REVERSE_PAGES = [\"builder\", \"run\", "
            "\"login\", \"dataset\"]"):
        assert marker in harness, marker


def test_builder_save_flash_clears_draft_once(app):
    """Draft cleanup: a successful create or edit leaves a
    one-time server flash naming the draft key, rendered
    on the next page for app.js to delete. Server-side, so
    no crafted link can trigger it. Without it the draft
    would linger after a save; with clearing on submit
    instead, a rejected submit would destroy it."""
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    assert client.post("/register", data={
        "username": "bc-saver", "password": PASSWORD,
        "accept_beta": "1", "accept_limits": "1",
    }).status_code == 302
    response = client.post("/datasets/new", data={
        "dataset_name": "Saved flash",
        "col_name": ["order_id"], "col_type": ["integer"],
        "col_required": ["1"],
    })
    assert response.status_code == 302
    location = response.headers["Location"]
    assert "builder_saved" not in location, location
    dataset_id = location.rstrip("/").split("/")[-1]
    page = client.get(location)
    assert page.status_code == 200
    assert ('data-builder-saved="datawatch-builder-draft:'
            'bc-saver:/datasets/new"') in \
        page.get_data(as_text=True)
    # One-time: the next page no longer carries it.
    page = client.get(location)
    assert "data-builder-saved" not in \
        page.get_data(as_text=True)
    response = client.post(
        f"/datasets/{dataset_id}/edit", data={
            "dataset_name": "Saved flash",
            "col_name": ["order_id"], "col_type": ["integer"],
            "col_required": ["1"], "action": "save",
        })
    assert response.status_code == 302
    page = client.get(response.headers["Location"])
    assert (f'data-builder-saved="datawatch-builder-draft:'
            f'bc-saver:/datasets/{dataset_id}/edit"') in \
        page.get_data(as_text=True)
    app_js = open("static/app.js").read()
    assert "data-builder-saved" in app_js
    assert "builder_saved" not in app_js
    # Another tab clearing the draft stops autosave here.
    draft_js = open("static/builder-draft.js").read()
    assert "clearedElsewhere" in draft_js
    assert 'addEventListener("storage"' in draft_js
