"""Track II pins: webhook signing routes extracted from
recurring.py into webhook_signing_routes.py."""

import subprocess
import sys

import recurring
import store
import webhook_signing_routes
from app import create_app

MOVED = [
    "SIGNING_STEP_UP_POOL",
    "_signing_step_up",
    "webhook_signing_end_overlap",
    "webhook_signing_generate",
    "webhook_signing_limiter",
    "webhook_signing_revoke",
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
        assert getattr(recurring, name) is getattr(
            webhook_signing_routes, name), name
    assert webhook_signing_routes.SIGNING_STEP_UP_POOL == (
        "webhook_signing")
    assert webhook_signing_routes.webhook_signing_limiter.limit == 10
    assert webhook_signing_routes.webhook_signing_limiter.window == 3600


def test_leaf_import_without_recurring():
    code = (
        "import sys; import webhook_signing_routes; "
        "assert 'recurring' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_signing_routes_and_total(tmp_path):
    app = create_app(str(tmp_path / "ii.db"))
    rules = list(app.url_map.iter_rules())
    by_endpoint = {r.endpoint: r for r in rules}
    expected = {
        "recurring.webhook_signing_generate": (
            "/datasets/<int:dataset_id>/webhook-signing",
            webhook_signing_routes.webhook_signing_generate),
        "recurring.webhook_signing_end_overlap": (
            "/datasets/<int:dataset_id>/webhook-signing/end-overlap",
            webhook_signing_routes.webhook_signing_end_overlap),
        "recurring.webhook_signing_revoke": (
            "/datasets/<int:dataset_id>/webhook-signing/revoke",
            webhook_signing_routes.webhook_signing_revoke),
    }
    for endpoint, (rule, view) in expected.items():
        assert by_endpoint[endpoint].rule == rule
        assert by_endpoint[endpoint].methods - {
            "HEAD", "OPTIONS"} == {"POST"}
        assert app.view_functions[endpoint] is view
    assert len(rules) == 110
    order = [r.endpoint for r in rules]
    assert order.index("recurring.webhook_test") < order.index(
        "recurring.webhook_signing_generate")
    assert order.index("recurring.webhook_signing_revoke") < (
        order.index("recurring.create_share"))


def test_generate_and_revoke_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-ii")
    webhook_signing_routes.webhook_signing_limiter._hits.clear()
    app = create_app(str(tmp_path / "ii.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    db = app.config["DB_PATH"]
    store.init_db(db)
    anon = app.test_client()
    refused = anon.post("/datasets/1/webhook-signing", data={})
    assert refused.status_code == 302
    client = app.test_client()
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing",
        data={"overlap_seconds": "0"})
    assert resp.status_code == 200
    assert "whsec_" in resp.get_data(as_text=True)
    assert store.webhook_signing_status(db, dataset_id) is not None
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing/end-overlap",
        data={"password": "password123"})
    assert resp.status_code == 302
    resp = client.post(
        f"/datasets/{dataset_id}/webhook-signing/revoke",
        data={"password": "password123"})
    assert resp.status_code == 302
    assert store.webhook_signing_status(db, dataset_id) is None
