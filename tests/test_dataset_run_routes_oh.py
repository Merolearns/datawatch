"""Track OH pins: the run-execution views live in dataset_run_routes.

dataset_run and dataset_run_now moved verbatim from
dataset_detail_routes.py into the dataset_run_routes leaf.
These pins hold the identity chain (leaf, dataset_detail_routes,
and builder_routes all bind the identical objects), the leaf's
import isolation, the pickle paths in both directions, the
route table total and the two endpoints, and an end-to-end
round trip through both views.
"""

import pickle
import subprocess
import sys

import pytest

import app as app_module
import builder_routes
import dataset_detail_routes
import dataset_run_routes
import store

MOVED = ("dataset_run", "dataset_run_now")

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}

CLEAN_CSV = "order_id,amount\n1,10\n2,20\n"


def test_identity_across_chain():
    for name in MOVED:
        leaf_obj = getattr(dataset_run_routes, name)
        assert getattr(dataset_detail_routes, name) is leaf_obj
        assert getattr(builder_routes, name) is leaf_obj
        assert leaf_obj.__module__ == "dataset_run_routes"


def test_resident_views_stay_in_dataset_detail_routes():
    for name in ("dataset_detail", "dataset_tags_add",
                 "dataset_tags_remove", "dataset_schedule",
                 "dataset_alert_rules", "dataset_add_allowed_value"):
        obj = getattr(dataset_detail_routes, name)
        assert obj.__module__ == "dataset_detail_routes", name
        assert getattr(builder_routes, name) is obj


def test_leaf_import_isolation():
    code = (
        "import sys; import dataset_run_routes; "
        "assert 'dataset_detail_routes' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path_and_old_path_resolves():
    for name in MOVED:
        obj = getattr(dataset_run_routes, name)
        blob = pickle.dumps(obj)
        assert b"dataset_run_routes" in blob
        assert pickle.loads(blob) is obj
        old_blob = (
            b"cdataset_detail_routes\n" + name.encode() + b"\n."
        )
        assert pickle.loads(old_blob) is obj


def test_route_total_and_run_endpoints():
    flask_app = app_module.create_app(":memory:")
    rules = list(flask_app.url_map.iter_rules())
    assert len(rules) == 110
    by_endpoint = {rule.endpoint: rule for rule in rules}
    run_rule = by_endpoint["dataset_run"]
    assert run_rule.rule == "/datasets/<int:dataset_id>/run"
    assert "POST" in run_rule.methods
    now_rule = by_endpoint["dataset_run_now"]
    assert now_rule.rule == "/datasets/<int:dataset_id>/run-now"
    assert "POST" in now_rule.methods


@pytest.fixture()
def client_and_dataset(tmp_path):
    db_path = str(tmp_path / "oh.db")
    flask_app = app_module.create_app(db_path)
    flask_app.config["WTF_CSRF_ENABLED"] = False
    client = flask_app.test_client()
    response = client.post("/register", data={
        "username": "oh_user",
        "password": "oh-password-123",
        "accept_beta": "1",
        "accept_limits": "1",
    })
    assert response.status_code in (200, 302)
    user = store.get_user(db_path, "oh_user")
    dataset_id = store.create_dataset(
        db_path, user["id"], "oh orders", CONTRACT)
    return client, dataset_id


def test_run_now_without_stored_file_round_trip(client_and_dataset):
    client, dataset_id = client_and_dataset
    response = client.post(f"/datasets/{dataset_id}/run-now")
    assert response.status_code == 200
    assert b"nothing to re-check yet" in response.data


def test_run_without_input_round_trip(client_and_dataset):
    client, dataset_id = client_and_dataset
    response = client.post(f"/datasets/{dataset_id}/run", data={})
    assert response.status_code == 200
    assert b"Upload a CSV, XLSX, JSON, or NDJSON file" in response.data


def test_run_then_run_now_round_trip(client_and_dataset):
    client, dataset_id = client_and_dataset
    response = client.post(
        f"/datasets/{dataset_id}/run", data={"csv_text": CLEAN_CSV})
    assert response.status_code == 302
    assert "/runs/" in response.headers["Location"]
    again = client.post(f"/datasets/{dataset_id}/run-now")
    assert again.status_code == 302
    assert "/runs/" in again.headers["Location"]
    assert again.headers["Location"] != response.headers["Location"]
