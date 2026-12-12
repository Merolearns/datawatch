"""Track Q: static caching, per-request hook skips, load harness smoke."""

import os
import re
import sys

import pytest

import store
from app import create_app

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "scripts")
)
import load_test  # noqa: E402


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


def test_static_assets_versioned_and_long_cached(app):
    client = app.test_client()
    landing = client.get("/").get_data(as_text=True)
    css = re.search(r"/static/style\.css\?v=([0-9a-f]{12})", landing)
    assert css, "stylesheet URL is not versioned"
    resp = client.get(f"/static/style.css?v={css.group(1)}")
    assert resp.status_code == 200
    assert "max-age=31536000" in resp.headers["Cache-Control"]


def test_favicon_ico_shorter_cache(app):
    resp = app.test_client().get("/favicon.ico")
    assert resp.status_code == 200
    assert "max-age=86400" in resp.headers["Cache-Control"]


def test_static_and_healthz_skip_session_lookup(app, monkeypatch):
    client = app.test_client()
    client.post(
        "/register", data={"username": "owner", "password": "password123"}
    )
    calls = []
    original = store.get_user_by_id

    def counting(db_path, user_id):
        calls.append(user_id)
        return original(db_path, user_id)

    monkeypatch.setattr(store, "get_user_by_id", counting)
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/healthz").status_code == 200
    assert client.get("/favicon.ico").status_code == 200
    assert calls == []
    # A real page still validates the session.
    assert client.get("/").status_code == 200
    assert calls


def test_load_harness_seed_and_percentile(tmp_path):
    db = str(tmp_path / "seed.db")
    manifest = load_test.seed(db, accounts=2, datasets_per=2, runs_per=2)
    assert len(manifest["users"]) == 2
    assert all(len(u["dataset_ids"]) == 2 for u in manifest["users"])
    assert all(len(u["run_ids"]) == 4 for u in manifest["users"])
    assert manifest["share_token"]
    assert load_test.percentile([1, 2, 3, 4], 50) == 2.5
    assert load_test.percentile([], 95) is None
    body, ctype = load_test.multipart_file("file", "o.csv", b"a,b\n", "tok")
    assert b"o.csv" in body and "multipart/form-data" in ctype


def test_load_harness_has_no_remote_target():
    # Local only by construction: no URL/base option exists to point
    # the harness at a deployed instance.
    source = open(load_test.__file__).read()
    assert "127.0.0.1" in source
    assert "--url" not in source and "--host" not in source
