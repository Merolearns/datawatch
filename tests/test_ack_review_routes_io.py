"""Track IO pins: backfill review and archive routes extracted
from ack_routes.py into ack_review_routes.py."""

import subprocess
import sys

import ack_review_routes
import ack_routes
import store
from app import create_app

MOVED = [
    "_ack_provisional_action",
    "dataset_adjust_backfill",
    "dataset_archive",
    "dataset_confirm_backfill",
    "dataset_rollback_backfill",
    "dataset_snooze_review",
    "dataset_unarchive",
    "render_dataset",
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
        assert getattr(ack_routes, name) is getattr(
            ack_review_routes, name), name
    assert ack_review_routes._issue_create_token is (
        ack_routes._issue_create_token)


def test_leaf_import_without_ack_routes():
    code = (
        "import sys; import ack_review_routes; "
        "assert 'ack_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_review_routes_and_total(tmp_path):
    app = create_app(str(tmp_path / "io.db"))
    rules = list(app.url_map.iter_rules())
    by_endpoint = {r.endpoint: r for r in rules}
    base = "/datasets/<int:dataset_id>"
    ack = base + "/warning-acknowledgements/<int:ack_id>"
    expected = {
        "dataset_confirm_backfill": (
            ack + "/backfill-confirm",
            ack_review_routes.dataset_confirm_backfill),
        "dataset_adjust_backfill": (
            ack + "/backfill-adjust",
            ack_review_routes.dataset_adjust_backfill),
        "dataset_rollback_backfill": (
            ack + "/backfill-rollback",
            ack_review_routes.dataset_rollback_backfill),
        "dataset_snooze_review": (
            ack + "/review-snooze",
            ack_review_routes.dataset_snooze_review),
        "dataset_archive": (
            base + "/archive",
            ack_review_routes.dataset_archive),
        "dataset_unarchive": (
            base + "/unarchive",
            ack_review_routes.dataset_unarchive),
    }
    for endpoint, (rule, view) in expected.items():
        assert by_endpoint[endpoint].rule == rule
        assert by_endpoint[endpoint].methods - {
            "HEAD", "OPTIONS"} == {"POST"}
        assert app.view_functions[endpoint] is view
    assert len(rules) == 110
    order = [r.endpoint for r in rules]
    assert order.index(
        "dataset_set_ack_aggregate_deviation_cap") < order.index(
        "dataset_confirm_backfill")
    assert order.index("dataset_unarchive") == (
        order.index("dataset_archive") + 1)


def test_archive_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-io")
    app = create_app(str(tmp_path / "io.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    db = app.config["DB_PATH"]
    store.init_db(db)
    anon = app.test_client()
    refused = anon.post("/datasets/1/archive", data={})
    assert refused.status_code == 302
    client = app.test_client()
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    resp = client.post(f"/datasets/{dataset_id}/archive", data={})
    assert resp.status_code == 302
    assert store.get_dataset(db, dataset_id)["archived_at"]
    again = client.post(f"/datasets/{dataset_id}/archive", data={})
    assert again.status_code == 400
    resp = client.post(f"/datasets/{dataset_id}/unarchive", data={})
    assert resp.status_code == 302
    assert not store.get_dataset(db, dataset_id)["archived_at"]
