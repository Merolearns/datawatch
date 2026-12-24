"""Track OW pins: the public share access helpers live in
share_access and are re-exported by share_links unchanged.

The helpers are the token-to-run lookup, the public response
wrapper, and the unavailable response behind the public share
page and its CSV downloads. Share tokens stay stored only as
SHA-256 hashes, expiry and revoke keep resolving to no run,
and dataset tags never appear on the public page.
"""

import pickle
import subprocess
import sys

import pytest

import monitor
import recurring
import share_access
import share_links
import store

MOVED = ("_public", "_shared_run", "_unavailable")


def test_identity_across_leaf_share_links_and_recurring():
    for name in MOVED:
        leaf = getattr(share_access, name)
        assert leaf is getattr(share_links, name)
        assert leaf is getattr(recurring, name)


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import share_access\n"
        "assert 'share_links' not in sys.modules\n"
        "assert 'recurring' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(share_access, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        payload = f"cshare_links\n{name}\n.".encode()
        assert pickle.loads(payload) is getattr(share_access, name)


def test_public_wraps_text_with_public_headers(tmp_path):
    app = _make_app(tmp_path)
    with app.app_context():
        resp = share_access._public("hello", status=201)
        assert resp.status_code == 201
        assert resp.get_data(as_text=True) == "hello"
        assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
        assert resp.headers["Cache-Control"] == "no-store"
        assert resp.headers["Pragma"] == "no-cache"


def test_public_passes_response_through(tmp_path):
    app = _make_app(tmp_path)
    with app.app_context():
        inner = share_access._public("x")
        assert share_access._public(inner, status=404) is inner


def _make_app(tmp_path):
    import app as app_module

    app = app_module.create_app(str(tmp_path / "ow.db"))
    store.init_db(app.config["DB_PATH"])
    return app


def _seed_run(db_path):
    user_id = store.create_user(db_path, "ow_user", "hash")
    contract = {
        "columns": [
            {"name": "id", "type": "integer", "required": True},
            {"name": "amount", "type": "number", "required": True},
        ]
    }
    dataset_id = store.create_dataset(db_path, user_id, "OW data", contract)
    dataset = store.get_dataset(db_path, dataset_id)
    run_id, _result = monitor.execute_run(
        db_path, dataset, "id,amount\n1,10\n2,oops\n", "ow.csv")
    return user_id, dataset_id, run_id


def test_shared_run_round_trip(tmp_path):
    app = _make_app(tmp_path)
    db_path = app.config["DB_PATH"]
    user_id, dataset_id, run_id = _seed_run(db_path)
    store.add_dataset_tags(db_path, dataset_id, user_id, ["owtagsecret"])
    store.create_share_link(
        db_path, run_id, "ow-token-active", "2999-01-01T00:00:00+00:00")
    store.create_share_link(
        db_path, run_id, "ow-token-expired", "2000-01-01T00:00:00+00:00")
    with app.test_request_context():
        link, run = share_access._shared_run("ow-token-active")
        assert link is not None and link["run_id"] == run_id
        assert run is not None and run["id"] == run_id
        assert share_access._shared_run("ow-token-expired") == (None, None)
        assert share_access._shared_run("ow-token-unknown") == (None, None)
        assert share_access._shared_run("") == (None, None)
    # Revoke resolves to no run as well.
    active = [
        row for row in store.list_share_links(db_path, run_id)
        if row["expires_at"].startswith("2999")
    ][0]
    assert store.revoke_share_link(db_path, active["id"], run_id, user_id)
    with app.test_request_context():
        assert share_access._shared_run("ow-token-active") == (None, None)


def test_unavailable_round_trip(tmp_path):
    app = _make_app(tmp_path)
    with app.test_request_context():
        resp = share_access._unavailable()
        assert resp.status_code == 404
        assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"
        assert resp.headers["Cache-Control"] == "no-store"


def test_unavailable_rate_limited_round_trip(tmp_path):
    app = _make_app(tmp_path)
    with app.test_request_context():
        resp = None
        for _ in range(70):
            resp = share_access._unavailable(invalid_token=True)
            if resp.status_code == 429:
                break
        assert resp is not None and resp.status_code == 429
        assert int(resp.headers["Retry-After"]) > 0
        assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_leaf_globals_bind_identical_objects():
    import recurring_helpers

    assert share_access.store is store
    assert share_access._db is recurring_helpers._db
    assert share_access._invalid_attempt is recurring_helpers._invalid_attempt
    assert share_access._no_store is recurring_helpers._no_store


def test_share_page_http_round_trip_hides_tags(tmp_path):
    app = _make_app(tmp_path)
    db_path = app.config["DB_PATH"]
    user_id, dataset_id, run_id = _seed_run(db_path)
    store.add_dataset_tags(db_path, dataset_id, user_id, ["owtagsecret"])
    store.create_share_link(
        db_path, run_id, "ow-token-page", "2999-01-01T00:00:00+00:00")
    client = app.test_client()
    resp = client.get("/share/ow-token-page")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "OW data" in body
    assert "owtagsecret" not in body
    assert resp.headers["X-Robots-Tag"] == "noindex, nofollow"
    links = store.list_share_links(db_path, run_id)
    assert links[0]["open_count"] == 1
    missing = client.get("/share/ow-token-missing")
    assert missing.status_code == 404


def test_share_downloads_http_round_trip(tmp_path):
    app = _make_app(tmp_path)
    db_path = app.config["DB_PATH"]
    _user_id, _dataset_id, run_id = _seed_run(db_path)
    store.create_share_link(
        db_path, run_id, "ow-token-csv", "2999-01-01T00:00:00+00:00")
    client = app.test_client()
    clean = client.get("/share/ow-token-csv/clean.csv")
    assert clean.status_code == 200
    assert clean.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert '"1","10"' in clean.get_data(as_text=True)
    violations = client.get("/share/ow-token-csv/violations.csv")
    assert violations.status_code == 200
    assert "amount" in violations.get_data(as_text=True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
