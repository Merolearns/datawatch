"""Track DW: request body cap proof.

The app refuses bodies over 5 MB with 413 before parsing on
the checker, dataset upload, and ingest paths. The 8 MB edge
cap was applied to the live Caddyfile on Dec 15, 2026 and
verified per docs/edge-body-cap.md; the ops page states both
caps plainly.
"""

import io
import re
from pathlib import Path

import pytest

import checker
import monitor
import store
from app import create_app

ROOT = Path(__file__).resolve().parent.parent
APP_CAP = 5 * 1024 * 1024
CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-dw")
    yield


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True,
                      WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register", data={
        "username": "owner",
        "password": "password123"})
    return client


def _dataset(db):
    user = store.get_user(db, "owner")
    return store.create_dataset(
        db, user["id"], "orders", CONTRACT)


def _no_parse(*args, **kwargs):
    raise AssertionError("oversize body reached parsing")


def test_checker_oversize_refused_before_parsing(
        app, monkeypatch):
    monkeypatch.setattr(checker, "read_upload", _no_parse)
    # Positive control: an under-cap body reaches the parser,
    # so the patch is wired into this route.
    with pytest.raises(AssertionError):
        app.test_client().post(
            "/check",
            data={"template": "infer",
                  "file": (io.BytesIO(b"a\n1\n"),
                           "small.csv")},
            content_type="multipart/form-data")
    resp = app.test_client().post(
        "/check",
        data={
            "template": "infer",
            "file": (io.BytesIO(b"x" * (APP_CAP + 1)),
                     "big.csv"),
        },
        content_type="multipart/form-data")
    assert resp.status_code == 413
    assert "5 MB" in resp.get_data(as_text=True)


def test_upload_oversize_refused_before_run(
        client, db, monkeypatch):
    dataset_id = _dataset(db)
    monkeypatch.setattr(monitor, "execute_run", _no_parse)
    with pytest.raises(AssertionError):
        client.post(
            f"/datasets/{dataset_id}/run",
            data={"csv_file": (
                io.BytesIO(b"order_id\n1\n"), "small.csv")},
            content_type="multipart/form-data")
    resp = client.post(
        f"/datasets/{dataset_id}/run",
        data={"csv_file": (
            io.BytesIO(b"x" * (APP_CAP + 1)), "big.csv")},
        content_type="multipart/form-data")
    assert resp.status_code == 413
    assert "5 MB" in resp.get_data(as_text=True)


def test_ingest_oversize_refused_before_run(
        client, db, monkeypatch):
    dataset_id = _dataset(db)
    page = client.post(
        "/account/api-keys",
        data={"name": "ci"}).get_data(as_text=True)
    key = re.search(
        r'value="(dw_live_[^"]+)"', page).group(1)
    monkeypatch.setattr(monitor, "execute_run", _no_parse)
    with pytest.raises(AssertionError):
        client.post(
            f"/api/datasets/{dataset_id}/ingest",
            data=b"order_id\n1\n",
            headers={"X-API-Key": key},
            content_type="text/csv")
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data=b"a\n" + b"x" * APP_CAP,
        headers={"X-API-Key": key},
        content_type="text/csv")
    assert resp.status_code == 413
    assert resp.is_json
    assert "5 MB" in resp.json["error"]


def test_ops_page_states_edge_cap_honestly(client, db):
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1"
            " WHERE username = 'owner'")
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "app refuses request bodies over 5 MB" in body
    assert "8 MB" in body
    assert "applied to the live" in body
    assert "Dec 15, 2026" in body
    assert "docs/edge-body-cap.md" in body


def test_edge_cap_docs_and_snippet_pins(app):
    assert app.config["MAX_CONTENT_LENGTH"] == APP_CAP
    snippet = (ROOT / "deploy" / "caddy-snippet").read_text()
    assert "request_body" in snippet
    assert "max_size 8MB" in snippet
    doc = (ROOT / "docs" / "edge-body-cap.md").read_text()
    for needle in (
            "caddy validate",
            "caddy reload",
            "Rollback",
            "do not append a second",
            "9437184",
            "6291456",
            "applied and verified on Dec 15, 2026",
            "Caddyfile.bak-20261215-dw",
            "Diff gate",
            "single-file bind mount",
            "8000000",
            "another tenant"):
        assert needle in doc, needle
