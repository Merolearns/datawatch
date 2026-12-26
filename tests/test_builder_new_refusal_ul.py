"""Track UL pins: the create-state refusal render leaf.

builder_new_refusal.render_create_state_refusal holds the
mismatch / gone / expired refusal block that used to sit
inline in builder_new_routes.dataset_new. These pins hold:
the leaf module home, the module-object seams in both
directions (the resident calls the leaf through its module
object; the leaf resolves store, the renderer, and the
prefill helpers through the resident module object), the
exact refusal texts, and the end-to-end create-once round
trips through the test client.
"""

import pickle
import re
import subprocess
import sys

import pytest
from flask import request

import builder_new_refusal
import builder_new_routes
import store
from app import create_app


GONE_ERROR = (
    "This form created a dataset earlier, but "
    "that dataset has since been deleted, so "
    "nothing was restored. Submit this form "
    "again to create a new dataset with the "
    "values below, or leave this page to "
    "cancel."
)
EXPIRED_ERROR = (
    "This form was already submitted more "
    "than seven days ago, so it cannot be "
    "reused. Nothing was created. Check your "
    "dashboard for the dataset it created, or "
    "submit this form again to create a "
    "separate dataset with the values below."
)
MISMATCH_ERROR = (
    "This form was already submitted and "
    "created \u201ctokend\u201d. "
    "The changes in this retry were not saved. "
    "Open that dataset from your dashboard, or "
    "submit this form again to create a "
    "separate dataset with the values below."
)

RENDER_KWARGS = dict(
    dataset_name="tokend",
    contract_origin="form",
    template_slug=None,
    template_variant=None,
    example_slug=None,
)


@pytest.fixture()
def app(tmp_path):
    db = str(tmp_path / "ul.db")
    app = create_app(db)
    app.config["TESTING"] = True
    store.init_db(db)
    return app


def _call_refusal(app, state, dataset_id=7):
    with app.test_request_context(
            "/datasets/new", method="POST",
            data={"dataset_name": "tokend"}):
        return builder_new_refusal.render_create_state_refusal(
            state, dataset_id, request.form, **RENDER_KWARGS)


def test_leaf_module_home():
    fn = builder_new_refusal.render_create_state_refusal
    assert fn.__module__ == "builder_new_refusal"


def test_dataset_new_stays_resident():
    assert builder_new_routes.dataset_new.__module__ == (
        "builder_new_routes")


def test_module_object_bindings_both_directions():
    assert builder_new_routes.builder_new_refusal is (
        builder_new_refusal)
    assert builder_new_refusal.builder_new_routes is (
        builder_new_routes)


def test_leaf_import_loads_no_builder_routes():
    code = (
        "import sys\n"
        "import builder_new_refusal\n"
        "assert 'builder_new_refusal' in sys.modules\n"
        "assert 'builder_new_routes' in sys.modules\n"
        "assert 'builder_routes' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_import_orders_both_ways():
    for code in (
        "import builder_new_routes, builder_new_refusal\n"
        "assert builder_new_routes.builder_new_refusal "
        "is builder_new_refusal\n",
        "import builder_new_refusal, builder_new_routes\n"
        "assert builder_new_refusal.builder_new_routes "
        "is builder_new_routes\n",
    ):
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol_2():
    fn = builder_new_refusal.render_create_state_refusal
    restored = pickle.loads(pickle.dumps(fn, protocol=2))
    assert restored is fn


def test_gone_refusal_exact(app, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        builder_new_routes, "_render_dataset_new",
        lambda **kw: seen.update(kw) or kw)
    _call_refusal(app, "gone")
    assert seen["error"] == GONE_ERROR
    assert seen["error_link"] is None
    assert seen["status"] == 409
    assert seen["dataset_name"] == "tokend"


def test_expired_refusal_exact(app, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        builder_new_routes, "_render_dataset_new",
        lambda **kw: seen.update(kw) or kw)
    _call_refusal(app, "expired")
    assert seen["error"] == EXPIRED_ERROR
    assert seen["error_link"] is None
    assert seen["status"] == 409


class _FakeStore:
    def __init__(self, row):
        self.row = row
        self.calls = 0

    def get_dataset(self, db_path, dataset_id):
        self.calls += 1
        return self.row


def test_mismatch_refusal_exact_with_link(app, monkeypatch):
    seen = {}
    fake = _FakeStore({"name": "tokend"})
    monkeypatch.setattr(builder_new_routes, "store", fake)
    monkeypatch.setattr(
        builder_new_routes, "_render_dataset_new",
        lambda **kw: seen.update(kw) or kw)
    _call_refusal(app, "mismatch", dataset_id=7)
    assert seen["error"] == MISMATCH_ERROR
    assert seen["error_link"] == (
        "/datasets/7", "Open \u201ctokend\u201d")
    assert seen["status"] == 409
    # The verbatim block looks the original up twice:
    # once for the text, once for the link.
    assert fake.calls == 2


def test_prefill_helpers_resolve_through_resident(app, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        builder_new_routes, "_render_dataset_new",
        lambda **kw: seen.update(kw) or kw)
    monkeypatch.setattr(
        builder_new_routes, "_builder_prefill",
        lambda form: "PREFILL-SENTINEL")
    _call_refusal(app, "gone")
    assert seen["prefill"] == "PREFILL-SENTINEL"


def _field(html, name):
    m = re.search(r'name="%s" value="([^"]*)"' % name, html)
    return m.group(1) if m else ""


@pytest.fixture()
def client(app):
    client = app.test_client()
    page = client.get("/register").get_data(as_text=True)
    client.post("/register", data={
        "username": "ul_user",
        "email": "ul@example.com",
        "password": "ul-password-123",
        "accept_beta": "y",
        "accept_limits": "y",
        "csrf_token": _field(page, "csrf_token"),
    })
    page = client.get(
        "/beta-accept?next=/datasets/new").get_data(as_text=True)
    client.post("/beta-accept", data={
        "accept_beta": "1",
        "accept_limits": "1",
        "next": "/datasets/new",
        "csrf_token": _field(page, "csrf_token"),
    })
    return client


def _create_form(client):
    from werkzeug.datastructures import MultiDict
    page = client.get("/datasets/new").get_data(as_text=True)
    return MultiDict([
        ("create_token", _field(page, "create_token")),
        ("csrf_token", _field(page, "csrf_token")),
        ("dataset_name", "tokend"),
        ("col_name", "id"),
        ("col_type", "integer"),
    ])


def test_client_create_replay_mismatch_gone_round_trip(
        app, client):
    form = _create_form(client)
    created = client.post("/datasets/new", data=form)
    assert created.status_code == 302
    location = created.headers["Location"]
    assert re.search(r"/datasets/\d+$", location)
    dataset_id = int(location.rstrip("/").split("/")[-1])

    replay = client.post("/datasets/new", data=form)
    assert replay.status_code == 302
    assert "notice=already-created" in replay.headers["Location"]

    from werkzeug.datastructures import MultiDict
    edited = MultiDict([
        (k, "edited-name" if k == "dataset_name" else v)
        for k, v in form.items(multi=True)
    ])
    mismatch = client.post("/datasets/new", data=edited)
    assert mismatch.status_code == 409
    body = mismatch.get_data(as_text=True)
    assert "This form was already submitted and" in body
    assert "The changes in this retry were not saved." in body

    db = app.config["DB_PATH"]
    uid = store.get_user(db, "ul_user")["id"]
    store.delete_dataset(db, dataset_id, uid)
    gone = client.post("/datasets/new", data=form)
    assert gone.status_code == 409
    assert "that dataset has since been deleted" in (
        gone.get_data(as_text=True))


def test_client_expired_form_refused_round_trip(app, client):
    import sqlite3
    from datetime import datetime, timedelta
    form = _create_form(client)
    created = client.post("/datasets/new", data=form)
    assert created.status_code == 302

    db = app.config["DB_PATH"]
    con = sqlite3.connect(db)
    stamp = con.execute(
        "SELECT created_at FROM builder_create_tokens"
    ).fetchone()[0]
    aged = (datetime.fromisoformat(stamp)
            - timedelta(days=8)).isoformat()
    con.execute(
        "UPDATE builder_create_tokens SET created_at = ?",
        (aged,))
    con.commit()
    con.close()

    refused = client.post("/datasets/new", data=form)
    assert refused.status_code == 409
    assert "more than seven days ago" in (
        refused.get_data(as_text=True))
    uid = store.get_user(db, "ul_user")["id"]
    assert len(store.list_datasets(db, uid)) == 1


def test_leaf_patch_intercepts_dataset_new(app, client, monkeypatch):
    from flask import Response
    form = _create_form(client)
    created = client.post("/datasets/new", data=form)
    assert created.status_code == 302

    def sentinel(*args, **kwargs):
        return Response("UL-SENTINEL", status=409)

    monkeypatch.setattr(
        builder_new_refusal, "render_create_state_refusal",
        sentinel)
    from werkzeug.datastructures import MultiDict
    edited = MultiDict([
        (k, "edited-name" if k == "dataset_name" else v)
        for k, v in form.items(multi=True)
    ])
    refused = client.post("/datasets/new", data=edited)
    assert refused.status_code == 409
    assert refused.get_data(as_text=True) == "UL-SENTINEL"
