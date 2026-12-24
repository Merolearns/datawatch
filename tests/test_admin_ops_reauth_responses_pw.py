"""Track PW pins: the step-up re-auth refusal response builders
live in admin_ops_reauth_responses, re-exported identically by
admin_ops_reauth, with response bodies, statuses, and headers
unchanged."""

import inspect
import pickle
import subprocess
import sys

import pytest
from flask import Flask

import admin_ops_reauth
import admin_ops_reauth_responses as leaf
import admin_ops_retry_form

NAMES = (
    "_spray_lock_response",
    "_failure_lock_response",
    "_inflight_refusal_response",
    "_busy_lock_response",
    "_wrong_password_response",
)


@pytest.fixture()
def ctx():
    app = Flask(__name__)
    app.secret_key = "pw-pins"
    with app.test_request_context(
            "/", method="POST", data={}):
        yield


def _body(response):
    return response.get_data(as_text=True)


def test_reexport_identity():
    for name in NAMES:
        assert getattr(admin_ops_reauth, name) is \
            getattr(leaf, name)


def test_retry_form_identity():
    assert leaf._ops_retry_form is \
        admin_ops_retry_form._ops_retry_form
    assert admin_ops_reauth._ops_retry_form is \
        leaf._ops_retry_form


def test_leaf_isolation():
    code = (
        "import sys; import admin_ops_reauth_responses; "
        "assert 'admin_ops_reauth' not in sys.modules, "
        "sorted(m for m in sys.modules "
        "if 'reauth' in m)")
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True)


def test_pickle_leaf_path():
    for name in NAMES:
        fn = getattr(leaf, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_pickle_old_path_resolves():
    for name in NAMES:
        blob = (
            "cadmin_ops_reauth\n" + name + "\n.").encode()
        assert pickle.loads(blob) is getattr(leaf, name)


def test_signatures():
    assert str(inspect.signature(
        leaf._spray_lock_response)) == \
        "(action, spray_scope, spray_unlock)"
    assert str(inspect.signature(
        leaf._failure_lock_response)) == "(action, unlock)"
    assert str(inspect.signature(
        leaf._inflight_refusal_response)) == "(action, scope)"
    assert str(inspect.signature(
        leaf._busy_lock_response)) == "(action)"
    assert str(inspect.signature(
        leaf._wrong_password_response)) == "(action, left)"


def test_spray_lock_ip_round_trip(ctx):
    response = leaf._spray_lock_response(
        "snooze", "ip", "2030-01-01 00:00 UTC")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "900"
    assert response.headers["Cache-Control"] == "no-store"
    body = _body(response)
    assert "from this network address" in body
    assert "locked until 2030-01-01 00:00 UTC" in body
    assert "review recent account activity" in body
    assert 'action="/admin/ops/snooze"' in body
    assert "disabled" in body


def test_spray_lock_global_default_unlock(ctx):
    response = leaf._spray_lock_response(
        "reset_mail_circuit", "global", None)
    body = _body(response)
    assert "across all admin accounts" in body
    assert "15 minutes from the first failure" in body
    assert 'action="/admin/ops/reset-mail-circuit"' in body


def test_failure_lock_round_trip(ctx):
    response = leaf._failure_lock_response(
        "correct_since", "2030-01-02 03:04 UTC")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "900"
    assert response.headers["Cache-Control"] == "no-store"
    body = _body(response)
    assert "locked until 2030-01-02 03:04 UTC" in body
    assert "DATAWATCH_SECRET_PREVIOUS_SINCE" in body
    assert 'action="/admin/ops/correct-since"' in body


def test_failure_lock_default_unlock(ctx):
    response = leaf._failure_lock_response("snooze", None)
    assert "15 minutes from the first failure" in \
        _body(response)


def test_inflight_refusal_round_trip(ctx):
    response = leaf._inflight_refusal_response(
        "snooze", "admin")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "30"
    assert response.headers["Cache-Control"] == "no-store"
    body = _body(response)
    assert "already in flight for your account" in body
    assert "This is not a lockout" in body
    assert "Try again after " in body


def test_inflight_refusal_unknown_scope(ctx):
    response = leaf._inflight_refusal_response(
        "snooze", "something-else")
    body = _body(response)
    assert "already in flight." in body
    assert "for your account" not in body
    assert "from this network address" not in body


def test_inflight_refusal_retry_at_frozen_clock(
        ctx, monkeypatch):
    import datetime

    import timeutil

    fixed = datetime.datetime(
        2030, 5, 6, 7, 8, 9,
        tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(timeutil, "utc_now", lambda: fixed)
    response = leaf._inflight_refusal_response(
        "snooze", "ip")
    assert "Try again after 07:08:39 UTC" in _body(response)


def test_busy_lock_round_trip(ctx):
    response = leaf._busy_lock_response("snooze")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "900"
    body = _body(response)
    assert "locked for up to" in body
    assert "refresh this page once the lock ends" in body


def test_wrong_password_attempts_left(ctx):
    response = leaf._wrong_password_response("snooze", 3)
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    assert "Retry-After" not in response.headers
    assert "3 attempts left before a 15-minute lock." in \
        _body(response)


def test_wrong_password_one_left(ctx):
    response = leaf._wrong_password_response("snooze", 1)
    assert "1 attempt left before a 15-minute lock." in \
        _body(response)


def test_wrong_password_none_left(ctx):
    response = leaf._wrong_password_response("snooze", 0)
    body = _body(response)
    assert "That was the last attempt; password " \
        "confirmation is now locked for 15 minutes." in body
