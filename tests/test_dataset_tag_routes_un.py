"""Track UN pins: dataset tag views extracted to the
dataset_tag_routes leaf.

dataset_detail_routes keeps thin wrappers under the
original names (a pre-existing pin holds the registered
views' module home there); the wrappers delegate to the
leaf through the dataset_tag_routes module object, and the
leaf resolves every collaborator through the
dataset_detail_routes module object at call time.
"""

import pickle
import subprocess
import sys

import pytest
from werkzeug.exceptions import NotFound

import builder_routes
import dataset_detail_routes
import dataset_tag_routes
import dataset_tags
import store
from app import create_app

MOVED = ("dataset_tags_add", "dataset_tags_remove")


def test_wrappers_keep_resident_module_home():
    for name in MOVED:
        assert getattr(dataset_detail_routes, name).__module__ == (
            "dataset_detail_routes"
        ), name


def test_leaf_functions_live_in_leaf():
    for name in MOVED:
        assert getattr(dataset_tag_routes, name).__module__ == (
            "dataset_tag_routes"
        ), name


def test_builder_routes_binds_the_wrappers():
    for name in MOVED:
        assert getattr(builder_routes, name) is getattr(
            dataset_detail_routes, name
        ), name


def test_leaf_resolves_collaborators_through_resident():
    assert dataset_tag_routes._routes is dataset_detail_routes


def test_wrapper_delegates_through_leaf_module_object(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        dataset_tag_routes, "dataset_tags_add", lambda dataset_id: sentinel
    )
    assert dataset_detail_routes.dataset_tags_add(123) is sentinel


def test_resident_collaborator_patch_governs_leaf_body(monkeypatch, tmp_path):
    monkeypatch.setattr(
        dataset_detail_routes.store, "get_dataset", lambda *a, **k: None
    )
    app = create_app(str(tmp_path / "seam.db"))
    with app.test_request_context("/datasets/1/tags", method="POST"):
        from flask import session

        session["user_id"] = 1
        with pytest.raises(NotFound):
            dataset_detail_routes.dataset_tags_add(1)


def test_registered_view_delegates_to_patched_leaf(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        dataset_tag_routes, "dataset_tags_remove", lambda dataset_id: sentinel
    )
    assert builder_routes.dataset_tags_remove(7) is sentinel


def test_resident_collaborators_present_for_leaf():
    for name in (
        "store",
        "current_app",
        "session",
        "request",
        "abort",
        "redirect",
        "url_for",
        "_render_dataset",
    ):
        assert hasattr(dataset_detail_routes, name), name


def test_pickle_by_leaf_path_round_trips():
    for name in MOVED:
        fn = getattr(dataset_tag_routes, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn, name


def test_pickle_by_resident_path_resolves_to_wrapper():
    for name in MOVED:
        fn = getattr(dataset_detail_routes, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn, name


def test_leaf_import_loads_no_builder_routes_or_app():
    code = (
        "import sys; import dataset_tag_routes; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules; "
        "assert dataset_tag_routes._routes.__name__ == "
        "'dataset_detail_routes'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_both_import_orders_in_subprocesses():
    for first in ("dataset_tag_routes", "dataset_detail_routes"):
        code = (
            f"import {first}; import dataset_detail_routes, "
            "dataset_tag_routes; "
            "assert dataset_tag_routes._routes is dataset_detail_routes; "
            "assert dataset_detail_routes.dataset_tags_add.__module__ "
            "== 'dataset_detail_routes'"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


def _client_with_dataset(tmp_path):
    db_path = str(tmp_path / "un.db")
    app = create_app(db_path)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    store.init_db(db_path)
    client = app.test_client()
    resp = client.post(
        "/register",
        data={
            "username": "unuser",
            "password": "un-pass-123",
            "email": "",
            "accept_beta": "1",
            "accept_limits": "1",
        },
    )
    assert resp.status_code == 302
    uid = store.get_user(db_path, "unuser")["id"]
    contract = {"columns": [{"name": "a", "type": "string"}]}
    ds = store.create_dataset(db_path, uid, "UN DS", contract)
    return client, db_path, uid, ds


def test_tags_round_trip_through_client(tmp_path):
    client, db_path, _uid, ds = _client_with_dataset(tmp_path)
    resp = client.post(f"/datasets/{ds}/tags", data={"tags": "alpha, beta"})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/datasets/{ds}#tags")
    assert dataset_tags.list_dataset_tags(db_path, ds) == ["alpha", "beta"]
    resp = client.post(f"/datasets/{ds}/tags", data={"tags": "z" * 40})
    assert resp.status_code == 400
    assert dataset_tags.list_dataset_tags(db_path, ds) == ["alpha", "beta"]
    resp = client.post(
        f"/datasets/{ds}/tags/remove", data={"tag": "alpha"}
    )
    assert resp.status_code == 302
    assert dataset_tags.list_dataset_tags(db_path, ds) == ["beta"]


def test_tags_views_refuse_other_users_dataset(tmp_path):
    client, db_path, _uid, ds = _client_with_dataset(tmp_path)
    other = store.create_user(db_path, "unother", "y" * 60)
    contract = {"columns": [{"name": "a", "type": "string"}]}
    other_ds = store.create_dataset(db_path, other, "Other DS", contract)
    resp = client.post(f"/datasets/{other_ds}/tags", data={"tags": "x"})
    assert resp.status_code == 404
    resp = client.post(
        f"/datasets/{other_ds}/tags/remove", data={"tag": "x"}
    )
    assert resp.status_code == 404
    assert dataset_tags.list_dataset_tags(db_path, other_ds) == []


def test_route_map_keeps_tag_routes_in_order(tmp_path):
    app = create_app(str(tmp_path / "routes.db"))
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    endpoints = [r.endpoint for r in rules]
    add = app.url_map._rules_by_endpoint["dataset_tags_add"][0]
    remove = app.url_map._rules_by_endpoint["dataset_tags_remove"][0]
    assert add.rule == "/datasets/<int:dataset_id>/tags"
    assert remove.rule == "/datasets/<int:dataset_id>/tags/remove"
    assert endpoints.index("dataset_tags_add") < endpoints.index(
        "dataset_tags_remove"
    )
