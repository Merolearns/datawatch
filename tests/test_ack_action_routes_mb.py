"""Track MB pins: per-acknowledgement action routes extracted
from ack_routes.py into ack_action_routes.py."""

import subprocess
import sys
from pathlib import Path

import ack_action_routes
import ack_create
import ack_routes
import monitor
import store
from app import create_app

MOVED = [
    "dataset_raise_acknowledgement_ceiling",
    "dataset_raise_acknowledgement_deviation_bound",
    "dataset_renew_acknowledgement",
    "dataset_revoke_acknowledgement",
    "dataset_set_acknowledgement_materiality",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
        {
            "name": "channel",
            "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
        {"name": "amount", "type": "number", "required": True,
         "min": 0},
    ],
}
WARN_ONLY = "order_id,channel,amount\n1,partner,10\n2,web,5\n"


def test_moved_names_identity():
    assert len(MOVED) == 5
    for name in MOVED:
        assert getattr(ack_routes, name) is getattr(
            ack_action_routes, name), name
    assert ack_action_routes.render_dataset is (
        ack_routes.render_dataset)
    assert ack_action_routes.login_required is (
        ack_routes.login_required)
    assert ack_action_routes.store is ack_routes.store


def test_leaf_import_without_ack_routes():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_action_routes; "
        "assert 'ack_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_action_routes_and_total(tmp_path):
    app = create_app(str(tmp_path / "mb.db"))
    rules = list(app.url_map.iter_rules())
    by_endpoint = {r.endpoint: r for r in rules}
    ack = ("/datasets/<int:dataset_id>"
           "/warning-acknowledgements/<int:ack_id>")
    expected = {
        "dataset_revoke_acknowledgement": (
            ack + "/revoke",
            ack_action_routes.dataset_revoke_acknowledgement),
        "dataset_raise_acknowledgement_ceiling": (
            ack + "/ceiling",
            ack_action_routes
            .dataset_raise_acknowledgement_ceiling),
        "dataset_renew_acknowledgement": (
            ack + "/renew",
            ack_action_routes.dataset_renew_acknowledgement),
        "dataset_raise_acknowledgement_deviation_bound": (
            ack + "/deviation-bound",
            ack_action_routes
            .dataset_raise_acknowledgement_deviation_bound),
        "dataset_set_acknowledgement_materiality": (
            ack + "/materiality",
            ack_action_routes
            .dataset_set_acknowledgement_materiality),
    }
    for endpoint, (rule, view) in expected.items():
        assert by_endpoint[endpoint].rule == rule
        assert by_endpoint[endpoint].methods - {
            "HEAD", "OPTIONS"} == {"POST"}
        assert app.view_functions[endpoint] is view
    assert len(rules) == 110
    order = [r.endpoint for r in rules]
    assert order.index(
        "dataset_revoke_acknowledgement") < order.index(
        "dataset_raise_acknowledgement_ceiling") < order.index(
        "dataset_renew_acknowledgement") < order.index(
        "dataset_raise_acknowledgement_deviation_bound"
        ) < order.index(
        "dataset_set_acknowledgement_materiality") < order.index(
        "dataset_set_ack_aggregate_cap")


def _seeded_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-mb")
    app = create_app(str(tmp_path / "mb.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    db = app.config["DB_PATH"]
    client = app.test_client()
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv",
                        source="manual")
    ack_id, error = ack_create.create_warning_acknowledgement(
        db, dataset_id, user["id"], column_name="channel",
        rule="allowed", value="partner", scope="days_30")
    assert error is None and ack_id
    return client, db, dataset_id, user["id"], ack_id


SUM_CONTRACT = {
    "name": "ledger",
    "columns": [
        {"name": "amount", "type": "number", "required": True},
    ],
    "cross_rules": [
        {"kind": "sum_equals", "column": "amount",
         "expected": 100, "severity": "warning"},
    ],
}


def test_action_round_trip(tmp_path, monkeypatch):
    client, db, dataset_id, user_id, ack_id = _seeded_client(
        tmp_path, monkeypatch)
    base = (f"/datasets/{dataset_id}"
            f"/warning-acknowledgements/{ack_id}")
    resp = client.post(base + "/ceiling", data={"ceiling": "50"})
    assert resp.status_code == 302
    rows = store.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert rows[0]["ceiling"] == 50
    resp = client.post(base + "/renew", data={})
    assert resp.status_code == 302
    resp = client.post(base + "/revoke", data={})
    assert resp.status_code == 302
    rows = store.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert rows[0]["status"] != "active"
    again = client.post(base + "/revoke", data={})
    assert again.status_code == 400


def test_aggregate_action_round_trip(tmp_path, monkeypatch):
    client, db, _dataset_id, user_id, _ack_id = _seeded_client(
        tmp_path, monkeypatch)
    dataset_id = store.create_dataset(
        db, user_id, "ledger", SUM_CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, "amount\n90\n",
                        "ledger.csv", source="manual")
    ack_id, error = ack_create.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="amount",
        rule="sum_equals", value=None)
    assert error is None and ack_id
    base = (f"/datasets/{dataset_id}"
            f"/warning-acknowledgements/{ack_id}")
    resp = client.post(
        base + "/materiality", data={"materiality_percent": "10"})
    assert resp.status_code == 302
    resp = client.post(
        base + "/deviation-bound", data={"deviation_bound": "40"})
    assert resp.status_code == 302
    rows = store.list_warning_acknowledgements(
        db, dataset_id, user_id)
    assert float(rows[0]["materiality_percent"]) == 10
    assert rows[0]["deviation_bound"] == "40"
