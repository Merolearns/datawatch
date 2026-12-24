"""Track PP pins: the manual source fetch slice in recurring_fetch.

recurring_settings keeps the registered fetch_now view as a thin
wrapper that injects its current limiter and error-page helper
into the leaf body at call time. These pins are written fresh for
the split; they do not read or copy any earlier suite.
"""

import os
import pickle
import re
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import pytest

import auth
import netguard
import pilot
import recurring
import recurring_fetch
import recurring_settings
import store
import store_init
from recurring_helpers import KeyRateLimiter

PASSWORD = "Pin-pass-123"
CSV_BODY = b"id\n1\n"


def test_source_header_reexported_identically():
    assert recurring_settings._source_header is recurring_fetch._source_header
    assert recurring._source_header is recurring_fetch._source_header


def test_fetch_now_wrapper_identity_and_signature():
    assert recurring.fetch_now is recurring_settings.fetch_now
    assert recurring_settings.fetch_now is not recurring_fetch.fetch_now
    assert recurring_fetch.fetch_now.__module__ == "recurring_fetch"
    import inspect

    assert list(inspect.signature(recurring_settings.fetch_now).parameters) == [
        "dataset_id"
    ]


def test_limiter_stays_resident_on_recurring_settings():
    limiter = recurring_settings.fetch_now_limiter
    assert isinstance(limiter, KeyRateLimiter)
    assert limiter.limit == 30
    assert limiter.window == 3600
    assert recurring.fetch_now_limiter is limiter


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import recurring_fetch, sys; "
        "assert 'recurring_settings' not in sys.modules; "
        "assert 'recurring' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_leaf_pickles_by_leaf_path_and_old_path_resolves():
    func = recurring_fetch._source_header
    assert pickle.loads(pickle.dumps(func)) is func
    original = func.__module__
    try:
        func.__module__ = "recurring_settings"
        blob = pickle.dumps(func)
    finally:
        func.__module__ = original
    assert pickle.loads(blob) is recurring_settings._source_header


def test_leaf_fetch_now_fails_closed_without_collaborators():
    with pytest.raises(TypeError):
        recurring_fetch.fetch_now(1)
    with pytest.raises(TypeError):
        recurring_fetch.fetch_now(1, limiter=KeyRateLimiter(limit=1, window=60))


def test_source_header_round_trip_matching_host():
    settings = {
        "source_url": "https://example.com/orders.csv",
        "source_header_name": "Authorization",
        "source_header_value": "Bearer abc",
        "source_header_host": "example.com",
    }
    assert recurring_fetch._source_header(settings) == (
        "Authorization",
        "Bearer abc",
    )


def test_source_header_round_trip_foreign_host_and_empty():
    settings = {
        "source_url": "https://example.com/orders.csv",
        "source_header_name": "Authorization",
        "source_header_value": "Bearer abc",
        "source_header_host": "other.example.com",
    }
    assert recurring_fetch._source_header(settings) is None
    assert recurring_fetch._source_header({}) is None


def _make_app(tmp_path):
    db_path = str(tmp_path / "pp.db")
    store_init.init_db(db_path)
    from app import create_app

    app = create_app(db_path)
    app.config["SESSION_COOKIE_SECURE"] = False
    return app, db_path


def _csrf(page_bytes):
    match = re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', page_bytes) or (
        re.search(rb'value="([^"]+)"[^>]*name="csrf_token"', page_bytes)
    )
    assert match, "no csrf token on page"
    return match.group(1).decode()


def _logged_in_client(tmp_path):
    app, db_path = _make_app(tmp_path)
    user_id = store.create_user(
        db_path, "pp_user", auth.hash_password(PASSWORD)
    )
    pilot.record_beta_acceptance(
        db_path, user_id, "pp-ip-hash", username="pp_user"
    )
    client = app.test_client()
    token = _csrf(client.get("/login").data)
    response = client.post(
        "/login",
        data={
            "username": "pp_user",
            "password": PASSWORD,
            "csrf_token": token,
        },
    )
    assert response.status_code == 302
    return app, db_path, client, user_id


def _dataset_with_source(db_path, user_id):
    dataset_id = store.create_dataset(
        db_path,
        user_id,
        "PP feed",
        {"columns": [{"name": "id", "type": "integer", "required": True}]},
    )
    store.upsert_dataset_settings(
        db_path, dataset_id, {"source_url": "https://example.com/orders.csv"}
    )
    return dataset_id


def test_fetch_now_route_registered_on_wrapper(tmp_path):
    app, _db_path, _client, _user_id = _logged_in_client(tmp_path)
    rules = {
        (rule.rule, rule.endpoint): set(rule.methods)
        for rule in app.url_map.iter_rules()
    }
    key = ("/datasets/<int:dataset_id>/fetch-now", "recurring.fetch_now")
    assert key in rules
    assert rules[key] == {"POST", "OPTIONS"}
    assert app.view_functions["recurring.fetch_now"] is (
        recurring_settings.fetch_now
    )
    settings_key = (
        "/datasets/<int:dataset_id>/recurring-settings",
        "recurring.recurring_settings",
    )
    assert settings_key in rules
    assert rules[settings_key] == {"POST", "OPTIONS"}


def test_fetch_now_round_trip_and_limiter_patch_seam(
    tmp_path, monkeypatch
):
    _app, db_path, client, user_id = _logged_in_client(tmp_path)
    dataset_id = _dataset_with_source(db_path, user_id)
    monkeypatch.setattr(
        netguard, "fetch_https_file", lambda *a, **k: (CSV_BODY, "text/csv")
    )
    token = _csrf(client.get(f"/datasets/{dataset_id}").data)

    first = client.post(
        f"/datasets/{dataset_id}/fetch-now", data={"csrf_token": token}
    )
    assert first.status_code == 302
    assert first.headers["Location"].startswith("/runs/")

    # Replacing the limiter on recurring_settings governs the leaf
    # body, because the wrapper passes the current object in.
    monkeypatch.setattr(
        recurring_settings,
        "fetch_now_limiter",
        KeyRateLimiter(limit=1, window=3600),
    )
    second = client.post(
        f"/datasets/{dataset_id}/fetch-now", data={"csrf_token": token}
    )
    assert second.status_code == 302
    third = client.post(
        f"/datasets/{dataset_id}/fetch-now", data={"csrf_token": token}
    )
    assert third.status_code == 429


def test_fetch_now_without_source_url_shows_error(tmp_path, monkeypatch):
    _app, db_path, client, user_id = _logged_in_client(tmp_path)
    dataset_id = store.create_dataset(
        db_path,
        user_id,
        "PP no source",
        {"columns": [{"name": "id", "type": "integer", "required": True}]},
    )
    token = _csrf(client.get(f"/datasets/{dataset_id}").data)
    response = client.post(
        f"/datasets/{dataset_id}/fetch-now", data={"csrf_token": token}
    )
    assert response.status_code == 400
