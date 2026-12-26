"""Track TF pins: the contract export view body lives in
contract_export_route; contract_io_routes keeps a thin wrapper
under the original name so the registered view keeps its module
home, and dashboard_routes re-exports the wrapper identically.
"""

import json
import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import auth
import builder_routes
import contract_export_route
import contract_io_routes
import dashboard_routes
import store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_app(tmp_path):
    import app as app_module

    db_path = str(tmp_path / "tf.db")
    flask_app = app_module.create_app(db_path)
    flask_app.config["TESTING"] = True
    return flask_app, db_path


def _login(client, db_path, user_id):
    user = store.get_user_by_id(db_path, user_id)
    with client.session_transaction() as sess:
        sess["user_id"] = user["id"]
        sess["username"] = user["username"]
        sess["session_version"] = user["session_version"]
        sess["user_created_at"] = user["created_at"]
        sess["session_epoch"] = user["session_epoch"]


def _seed(db_path, username="tf_owner", name="Weekly Sales!"):
    store.init_db(db_path)
    user_id = store.create_user(
        db_path, username, auth.hash_password("tf-password-1"))
    contract = {
        "columns": [
            {"name": "amount", "type": "number", "required": True,
             "severity": "error", "bogus_key": "drop me"},
            {"name": "note", "type": "string", "severity": "warning"},
        ],
        "expected_lists": {"regions": ["north", "south"]},
    }
    dataset_id = store.create_dataset(db_path, user_id, name, contract)
    return user_id, dataset_id


def test_wrapper_and_leaf_are_distinct_functions():
    assert (contract_io_routes.dataset_contract_export
            is not contract_export_route.dataset_contract_export)


def test_module_homes():
    assert (contract_io_routes.dataset_contract_export.__module__
            == "contract_io_routes")
    assert (contract_export_route.dataset_contract_export.__module__
            == "contract_export_route")


def test_dashboard_reexport_identity():
    assert (dashboard_routes.dataset_contract_export
            is contract_io_routes.dataset_contract_export)
    assert (dashboard_routes.dataset_contract_import
            is contract_io_routes.dataset_contract_import)


def test_constant_identity_at_every_hop():
    assert (contract_export_route._CONTRACT_COLUMN_KEYS
            is contract_io_routes._CONTRACT_COLUMN_KEYS)
    assert (contract_export_route._CONTRACT_COLUMN_KEYS
            is builder_routes._CONTRACT_COLUMN_KEYS)
    assert (contract_export_route._keep_contract_key
            is contract_io_routes._keep_contract_key)
    assert (contract_export_route.CONTRACT_EXPORT_FORMAT
            is contract_io_routes.CONTRACT_EXPORT_FORMAT)


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import contract_export_route; "
        "assert 'contract_export_route' in sys.modules; "
        "assert 'contract_io_routes' not in sys.modules; "
        "assert 'dashboard_routes' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(
        contract_export_route.dataset_contract_export, protocol=2)
    assert pickle.loads(blob) is (
        contract_export_route.dataset_contract_export)


def test_pickle_by_wrapper_path_protocol_2():
    blob = pickle.dumps(
        contract_io_routes.dataset_contract_export, protocol=2)
    assert pickle.loads(blob) is (
        contract_io_routes.dataset_contract_export)


def test_route_map_total_and_contract_entries(tmp_path):
    flask_app, _ = _make_app(tmp_path)
    rules = [
        (rule.rule, rule.endpoint, tuple(sorted(rule.methods)))
        for rule in flask_app.url_map.iter_rules()
    ]
    assert len(rules) == 110
    export_entry = (
        "/datasets/<int:dataset_id>/contract.json",
        "dataset_contract_export",
        ("GET", "HEAD", "OPTIONS"),
    )
    import_entry = (
        "/datasets/import-contract",
        "dataset_contract_import",
        ("OPTIONS", "POST"),
    )
    assert export_entry in rules
    assert import_entry in rules
    assert rules.index(export_entry) + 1 == rules.index(import_entry)


def test_registered_view_module_home(tmp_path):
    flask_app, _ = _make_app(tmp_path)
    view = flask_app.view_functions["dataset_contract_export"]
    assert view.__module__ == "contract_io_routes"


def test_export_round_trip(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    user_id, dataset_id = _seed(db_path)
    client = flask_app.test_client()
    _login(client, db_path, user_id)
    resp = client.get(f"/datasets/{dataset_id}/contract.json")
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["Content-Disposition"] == (
        'attachment; filename="Weekly-Sales-contract.json"')
    payload = json.loads(resp.get_data(as_text=True))
    assert payload["format"] == contract_io_routes.CONTRACT_EXPORT_FORMAT
    assert payload["version"] == 1
    assert payload["name"] == "Weekly Sales!"
    columns = payload["contract"]["columns"]
    assert columns == [
        {"name": "amount", "type": "number", "required": True,
         "unique": None, "min": None, "max": None, "pattern": None,
         "allowed": None, "aliases": None},
        {"name": "note", "type": "string", "required": None,
         "unique": None, "min": None, "max": None, "pattern": None,
         "allowed": None, "aliases": None, "severity": "warning"},
    ]
    assert payload["contract"]["expected_lists"] == {
        "regions": ["north", "south"]}


def test_export_other_users_dataset_is_404(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    _, dataset_id = _seed(db_path)
    other_id = store.create_user(
        db_path, "tf_other", auth.hash_password("tf-password-2"))
    client = flask_app.test_client()
    _login(client, db_path, other_id)
    resp = client.get(f"/datasets/{dataset_id}/contract.json")
    assert resp.status_code == 404


def test_export_missing_dataset_is_404(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    user_id, _ = _seed(db_path)
    client = flask_app.test_client()
    _login(client, db_path, user_id)
    resp = client.get("/datasets/999999/contract.json")
    assert resp.status_code == 404


def test_leaf_patch_governs_wrapper(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        contract_export_route, "dataset_contract_export",
        lambda dataset_id: sentinel)
    assert contract_io_routes.dataset_contract_export(123) is sentinel


def test_wrapper_patch_does_not_rebind_leaf(monkeypatch):
    leaf_fn = contract_export_route.dataset_contract_export
    monkeypatch.setattr(
        contract_io_routes, "dataset_contract_export",
        lambda dataset_id: None)
    assert contract_export_route.dataset_contract_export is leaf_fn
