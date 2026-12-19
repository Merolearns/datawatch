"""Track LA pins: webhook signing step-up confirmation
extracted from webhook_signing_routes.py into
webhook_signing_step_up.py."""

import subprocess
import sys

import recurring
import store
import webhook_signing_routes
import webhook_signing_step_up
from app import create_app

MOVED = [
    "SIGNING_STEP_UP_POOL",
    "_signing_step_up",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}


def test_moved_names_identity():
    for name in MOVED:
        assert getattr(webhook_signing_step_up, name) is getattr(
            webhook_signing_routes, name), name
        assert getattr(recurring, name) is getattr(
            webhook_signing_step_up, name), name
    assert webhook_signing_step_up.SIGNING_STEP_UP_POOL == (
        "webhook_signing")


def test_leaf_import_without_routes_or_recurring():
    code = (
        "import sys; import webhook_signing_step_up; "
        "assert 'webhook_signing_routes' not in sys.modules; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_step_up_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-la")
    webhook_signing_routes.webhook_signing_limiter._hits.clear()
    app = create_app(str(tmp_path / "la.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    db = app.config["DB_PATH"]
    store.init_db(db)
    client = app.test_client()
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    # First generation needs no step-up.
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing",
        data={"overlap_seconds": "0"})
    assert resp.status_code == 200
    first = store.webhook_signing_status(db, dataset_id)
    assert first is not None
    # Rotation with a wrong password is refused by the
    # leaf step-up and changes nothing.
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing",
        data={"overlap_seconds": "0",
              "password": "wrong-password"})
    assert resp.status_code == 403
    assert store.webhook_signing_status(
        db, dataset_id)["fingerprint"] == first["fingerprint"]
    # Rotation with the right password succeeds.
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing",
        data={"overlap_seconds": "0",
              "password": "password123"})
    assert resp.status_code == 200
    rotated = store.webhook_signing_status(db, dataset_id)
    assert rotated["fingerprint"] != first["fingerprint"]
    # Revoke with the right password clears the secret.
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing/revoke",
        data={"password": "password123"})
    assert resp.status_code == 302
    assert store.webhook_signing_status(db, dataset_id) is None


def test_step_up_unknown_user_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-la")
    app = create_app(str(tmp_path / "la2.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    db = app.config["DB_PATH"]
    store.init_db(db)
    anon = app.test_client()
    refused = anon.post(
        "/datasets/1/webhook-signing/revoke",
        data={"password": "password123"})
    assert refused.status_code == 302
