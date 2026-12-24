"""Track PX pins: render_dataset lives in dataset_render.

The shared dataset page renderer moved verbatim from
ack_review_routes.py into the dataset_render leaf. ack_review_routes
re-exports it, so the identity chain leaf -> ack_review_routes ->
ack_routes / ack_action_routes is one object, the six review views
stay resident in ack_review_routes (their module home is pinned by
the EW route suite), and the route table is unchanged.
"""

import inspect
import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import ack_action_routes
import ack_review_routes
import ack_routes
import dataset_render
import route_helpers
import store
from auth import hash_password


def test_render_dataset_identity_chain():
    assert dataset_render.render_dataset is ack_review_routes.render_dataset
    assert ack_routes.render_dataset is dataset_render.render_dataset
    assert ack_action_routes.render_dataset is dataset_render.render_dataset


def test_issue_create_token_identity():
    assert dataset_render._issue_create_token is (
        route_helpers.issue_create_token)
    assert ack_review_routes._issue_create_token is (
        dataset_render._issue_create_token)


def test_render_dataset_signature_unchanged():
    params = list(inspect.signature(dataset_render.render_dataset).parameters.values())
    assert [p.name for p in params] == [
        "dataset", "error", "alert_prefill", "notice", "error_link"]
    assert all(p.default is None for p in params[1:])


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import dataset_render\n"
        "assert 'ack_review_routes' not in sys.modules\n"
        "assert 'ack_routes' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))),
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_leaf_and_old_paths_resolve_to_same_object():
    leaf_obj = pickle.loads(b"cdataset_render\nrender_dataset\n.")
    old_obj = pickle.loads(b"cack_review_routes\nrender_dataset\n.")
    assert leaf_obj is dataset_render.render_dataset
    assert old_obj is dataset_render.render_dataset


def test_review_views_stay_resident_in_ack_review_routes():
    for name in (
        "dataset_confirm_backfill", "dataset_adjust_backfill",
        "dataset_rollback_backfill", "dataset_snooze_review",
        "dataset_archive", "dataset_unarchive",
        "_ack_provisional_action",
    ):
        view = getattr(ack_review_routes, name)
        assert view.__module__ == "ack_review_routes", name
        assert getattr(ack_routes, name) is view, name


def _seeded_app(tmp_path):
    from app import create_app

    db_path = str(tmp_path / "px.db")
    app = create_app(db_path)
    store.init_db(db_path)
    user_id = store.create_user(db_path, "px_user", hash_password("px-pass-123"))
    contract = {"columns": [
        {"name": "amount", "type": "number", "required": True},
    ]}
    dataset_id = store.create_dataset(db_path, user_id, "PX Ledger", contract)
    return app, db_path, dataset_id


def test_route_total_unchanged(tmp_path):
    app, _db_path, _dataset_id = _seeded_app(tmp_path)
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110


def test_dataset_page_round_trip_through_reexport(tmp_path):
    import re

    app, _db_path, dataset_id = _seeded_app(tmp_path)
    client = app.test_client()
    login_page = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', login_page)
    resp = client.post(
        "/login",
        data={
            "username": "px_user",
            "password": "px-pass-123",
            "csrf_token": token.group(1) if token else "",
        },
    )
    assert resp.status_code in (302, 303)
    page = client.get(f"/datasets/{dataset_id}")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "PX Ledger" in body
    assert "amount" in body


def test_render_dataset_direct_call_round_trip(tmp_path):
    app, db_path, dataset_id = _seeded_app(tmp_path)
    dataset = store.get_dataset(db_path, dataset_id)
    with app.test_request_context(f"/datasets/{dataset_id}"):
        from flask import session

        session["user_id"] = dataset["user_id"]
        html = dataset_render.render_dataset(dataset)
    assert "PX Ledger" in html
    assert "amount" in html
