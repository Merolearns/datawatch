"""Track QR pins: dataset edit route lives in trust_edit_routes.

The edit view and its edit_page helper moved verbatim from
trust.register_routes into the leaf register(); trust re-exports the
register function identically and route shape is unchanged.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import store
import trust
import trust_edit_routes
from app import create_app


def _app(tmp_path):
    db = str(tmp_path / "qr.db")
    store.init_db(db)
    app = create_app(db)
    app.config["WTF_CSRF_ENABLED"] = False
    return app, db


def _login(client, user, username):
    with client.session_transaction() as sess:
        sess["user_id"] = user["id"]
        sess["username"] = username
        sess["session_epoch"] = user["session_epoch"]
        sess["session_version"] = user["session_version"]
        sess["user_created_at"] = user["created_at"]


def _dataset(db, username="qruser"):
    uid = store.create_user(db, username, "x-hash")
    contract = {
        "name": "QR Ds",
        "columns": [{"name": "id", "type": "integer"}],
    }
    did = store.create_dataset(db, uid, "QR Ds", contract)
    return store.get_user_by_id(db, uid), did


def test_register_reexport_identity():
    assert trust.register_edit_routes is trust_edit_routes.register
    assert trust_edit_routes.register.__module__ == "trust_edit_routes"


def test_register_pickle_by_leaf_and_old_paths():
    blob = pickle.dumps(trust_edit_routes.register)
    assert pickle.loads(blob) is trust_edit_routes.register
    old = pickle.dumps(trust.register_routes)
    assert pickle.loads(old) is trust.register_routes


def test_leaf_imports_without_trust():
    code = (
        "import trust_edit_routes, sys; "
        "print('trust' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
    )
    assert out.returncode == 0
    assert out.stdout.strip() == "False"


def test_route_total_and_edit_rule(tmp_path):
    app, _db = _app(tmp_path)
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    edit = [r for r in rules if r.rule == "/datasets/<int:dataset_id>/edit"]
    assert len(edit) == 1
    assert edit[0].endpoint == "dataset_edit"
    assert edit[0].methods == {"GET", "POST", "HEAD", "OPTIONS"}
    order = [r.rule for r in rules]
    assert order.index("/datasets/<int:dataset_id>/edit") < order.index(
        "/datasets/<int:dataset_id>/versions/<int:version_no>"
    )


def test_edit_get_round_trip(tmp_path):
    app, db = _app(tmp_path)
    user, did = _dataset(db)
    client = app.test_client()
    _login(client, user, "qruser")
    resp = client.get(f"/datasets/{did}/edit")
    assert resp.status_code == 200
    assert b"QR Ds" in resp.data


def test_edit_bad_action_round_trip(tmp_path):
    app, db = _app(tmp_path)
    user, did = _dataset(db)
    client = app.test_client()
    _login(client, user, "qruser")
    resp = client.post(f"/datasets/{did}/edit", data={"action": "bogus"})
    assert resp.status_code == 400
    assert b"Pick save or dry run." in resp.data


def test_edit_non_owner_gets_404(tmp_path):
    app, db = _app(tmp_path)
    _user, did = _dataset(db)
    other_id = store.create_user(db, "other", "y-hash")
    client = app.test_client()
    _login(client, store.get_user_by_id(db, other_id), "other")
    resp = client.get(f"/datasets/{did}/edit")
    assert resp.status_code == 404


def test_edit_anonymous_redirects_to_login(tmp_path):
    app, db = _app(tmp_path)
    _user, did = _dataset(db)
    client = app.test_client()
    resp = client.get(f"/datasets/{did}/edit")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


_FORM = {
    "dataset_name": "QR Ds",
    "col_name": ["id"],
    "col_type": ["integer"],
}


def test_edit_dry_run_round_trip(tmp_path):
    app, db = _app(tmp_path)
    user, did = _dataset(db)
    client = app.test_client()
    _login(client, user, "qruser")
    resp = client.post(
        f"/datasets/{did}/edit", data={**_FORM, "action": "dry_run"})
    assert resp.status_code == 200
    versions = store.list_contract_versions(db, did, user["id"])
    assert [v["version_no"] for v in versions or []] == [1]


def test_edit_save_unchanged_round_trip(tmp_path):
    app, db = _app(tmp_path)
    user, did = _dataset(db)
    client = app.test_client()
    _login(client, user, "qruser")
    resp = client.post(
        f"/datasets/{did}/edit", data={**_FORM, "action": "save"})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("?notice=unchanged")


def test_edit_save_changed_round_trip(tmp_path):
    app, db = _app(tmp_path)
    user, did = _dataset(db)
    client = app.test_client()
    _login(client, user, "qruser")
    form = {**_FORM, "dataset_name": "QR Ds Two", "action": "save"}
    resp = client.post(f"/datasets/{did}/edit", data=form)
    assert resp.status_code == 302
    assert store.get_dataset(db, did)["name"] == "QR Ds Two"
    versions = store.list_contract_versions(db, did, user["id"])
    assert sorted(v["version_no"] for v in versions or []) == [1, 2]
    page = client.get(f"/datasets/{did}/versions/2")
    assert page.status_code == 200
