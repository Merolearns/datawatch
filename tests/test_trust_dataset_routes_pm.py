"""Track PM pins: dataset delete/retention routes live in
trust_dataset_routes, re-exported through trust, behavior unchanged.
"""

import os
import pickle
import re
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import auth
import pilot
import store
import trust
import trust_dataset_routes
import trust_helpers
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}


def test_register_identity():
    assert trust.register_dataset_routes is trust_dataset_routes.register


def test_leaf_binding_identity():
    assert trust_dataset_routes.store is store
    assert trust_dataset_routes._parse_bounded_int \
        is trust_helpers._parse_bounded_int
    assert trust._parse_bounded_int is trust_helpers._parse_bounded_int


def test_leaf_isolation():
    code = (
        "import sys; import trust_dataset_routes; "
        "sys.exit(1 if 'trust' in sys.modules else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True)
    assert result.returncode == 0


def test_pickle_leaf_and_old_path():
    assert pickle.loads(pickle.dumps(trust_dataset_routes.register)) \
        is trust_dataset_routes.register
    old_path = b"ctrust\nregister_dataset_routes\n."
    assert pickle.loads(old_path) is trust_dataset_routes.register


def _seed(tmp_path):
    db_path = str(tmp_path / "app.db")
    store.init_db(db_path)
    app = create_app(db_path=db_path)
    user_id = store.create_user(
        db_path, "owner1", auth.hash_password("password-123"))
    pilot.record_beta_acceptance(
        db_path, user_id, "127.0.0.1", "owner1", method="seed")
    dataset_id = store.create_dataset(db_path, user_id, "orders", CONTRACT)
    return app, db_path, user_id, dataset_id


def _login(app, db_path, user_id, username):
    user = store.get_user_by_id(db_path, user_id)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = username
        sess["session_version"] = user["session_version"]
        sess["user_created_at"] = user["created_at"]
        sess["session_epoch"] = user["session_epoch"]
    return client


def test_route_total_and_moved_route_shape(tmp_path):
    app, _db, _uid, _did = _seed(tmp_path)
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    by_endpoint = {r.endpoint: r for r in rules}
    delete = by_endpoint["dataset_delete"]
    assert delete.rule == "/datasets/<int:dataset_id>/delete"
    assert delete.methods == {"GET", "POST", "HEAD", "OPTIONS"}
    retention = by_endpoint["dataset_retention"]
    assert retention.rule == "/datasets/<int:dataset_id>/retention"
    assert retention.methods == {"POST", "OPTIONS"}
    endpoints = [r.endpoint for r in rules]
    clone_at = endpoints.index("dataset_clone")
    assert endpoints[clone_at + 1] == "dataset_delete"
    assert endpoints[clone_at + 2] == "dataset_retention"


def _csrf(client, path):
    page = client.get(path)
    assert page.status_code == 200
    match = re.search(
        rb'name="csrf_token"[^>]*value="([^"]+)"', page.data)
    assert match is not None
    return match.group(1).decode()


def test_delete_round_trip(tmp_path):
    app, db_path, user_id, dataset_id = _seed(tmp_path)
    client = _login(app, db_path, user_id, "owner1")
    page = client.get(f"/datasets/{dataset_id}/delete")
    assert page.status_code == 200
    token = _csrf(client, f"/datasets/{dataset_id}/delete")
    done = client.post(
        f"/datasets/{dataset_id}/delete", data={"csrf_token": token})
    assert done.status_code == 302
    assert done.headers["Location"].endswith("/")
    assert store.get_dataset(db_path, dataset_id) is None


def test_delete_other_owner_404(tmp_path):
    app, db_path, user_id, dataset_id = _seed(tmp_path)
    other_id = store.create_user(
        db_path, "other1", auth.hash_password("password-456"))
    own_id = store.create_dataset(db_path, other_id, "theirs", CONTRACT)
    client = _login(app, db_path, other_id, "other1")
    assert client.get(f"/datasets/{dataset_id}/delete").status_code == 404
    token = _csrf(client, f"/datasets/{own_id}/delete")
    assert client.post(
        f"/datasets/{dataset_id}/delete",
        data={"csrf_token": token}).status_code == 404
    assert store.get_dataset(db_path, dataset_id) is not None


def test_moved_routes_require_login(tmp_path):
    app, db_path, user_id, dataset_id = _seed(tmp_path)
    client = app.test_client()
    token = _csrf(client, "/login")
    for response in (
        client.get(f"/datasets/{dataset_id}/delete"),
        client.post(f"/datasets/{dataset_id}/delete",
                    data={"csrf_token": token}),
        client.post(f"/datasets/{dataset_id}/retention",
                    data={"csrf_token": token, "retention_mode": "all"}),
    ):
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/login")
    assert store.get_dataset(db_path, dataset_id) is not None


def test_retention_other_owner_404(tmp_path):
    app, db_path, user_id, dataset_id = _seed(tmp_path)
    other_id = store.create_user(
        db_path, "other2", auth.hash_password("password-789"))
    own_id = store.create_dataset(db_path, other_id, "theirs2", CONTRACT)
    client = _login(app, db_path, other_id, "other2")
    token = _csrf(client, f"/datasets/{own_id}/delete")
    response = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "runs", "retention_runs": "5",
              "csrf_token": token})
    assert response.status_code == 404
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["retention_max_runs"] is None
    assert dataset["retention_days"] is None


def test_retention_round_trip(tmp_path):
    app, db_path, user_id, dataset_id = _seed(tmp_path)
    client = _login(app, db_path, user_id, "owner1")
    token = _csrf(client, f"/datasets/{dataset_id}/delete")
    done = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "runs", "retention_runs": "5",
              "csrf_token": token})
    assert done.status_code == 302
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["retention_max_runs"] == 5
    assert dataset["retention_days"] is None
    done = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "days", "retention_days": "30",
              "csrf_token": token})
    assert done.status_code == 302
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["retention_max_runs"] is None
    assert dataset["retention_days"] == 30
    done = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "all", "csrf_token": token})
    assert done.status_code == 302
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["retention_max_runs"] is None
    assert dataset["retention_days"] is None


def test_retention_invalid_round_trip(tmp_path):
    app, db_path, user_id, dataset_id = _seed(tmp_path)
    client = _login(app, db_path, user_id, "owner1")
    token = _csrf(client, f"/datasets/{dataset_id}/delete")
    bad_runs = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "runs", "retention_runs": "abc",
              "csrf_token": token})
    assert bad_runs.status_code == 200
    assert b"Keep last N runs must be a whole number" in bad_runs.data
    bad_days = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "days", "retention_days": "0",
              "csrf_token": token})
    assert bad_days.status_code == 200
    assert b"Keep runs for N days must be a whole number" in bad_days.data
    bad_mode = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "bogus", "csrf_token": token})
    assert bad_mode.status_code == 200
    assert b"Pick a valid retention setting." in bad_mode.data
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["retention_max_runs"] is None
    assert dataset["retention_days"] is None
