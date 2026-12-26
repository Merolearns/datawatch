"""Track SX pins: the group-rename accept view body lives in
ack_group_rename_routes.py; ack_routes keeps the login_required
wrapper the EW route pins require.

The leaf body is undecorated; the registered view is the
ack_routes wrapper (module home ack_routes), which delegates to
the leaf. These pins prove identity, the registration seam,
pickle resolution, and full HTTP round trips through the
wrapper into the leaf body.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import ack_group_rename_routes
import ack_routes
import auth
import dataset_render
import store
from app import create_app

CONTRACT = {
    "columns": [
        {"name": "id", "type": "integer", "required": True},
        {"name": "region", "type": "string", "required": True},
    ]
}


def test_leaf_body_module_home():
    assert (
        ack_group_rename_routes.dataset_accept_group_rename.__module__
        == "ack_group_rename_routes"
    )


def test_wrapper_module_home_and_distinct():
    assert ack_routes.dataset_accept_group_rename.__module__ == (
        "ack_routes"
    )
    assert ack_routes.dataset_accept_group_rename is not (
        ack_group_rename_routes.dataset_accept_group_rename
    )


def test_wrapper_binds_leaf_module():
    assert ack_routes.ack_group_rename_routes is (
        ack_group_rename_routes
    )


def test_leaf_collaborator_identity():
    assert ack_group_rename_routes.store is store
    assert ack_group_rename_routes.render_dataset is (
        dataset_render.render_dataset
    )
    assert ack_group_rename_routes.render_dataset is (
        ack_routes.render_dataset
    )


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_group_rename_routes\n"
        "assert 'ack_routes' not in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_leaf_path_protocol2():
    blob = pickle.dumps(
        ack_group_rename_routes.dataset_accept_group_rename, protocol=2
    )
    assert pickle.loads(blob) is (
        ack_group_rename_routes.dataset_accept_group_rename
    )


def test_pickle_wrapper_path_protocol2():
    blob = pickle.dumps(ack_routes.dataset_accept_group_rename, protocol=2)
    assert pickle.loads(blob) is ack_routes.dataset_accept_group_rename


def _seed(tmp_path):
    db_path = str(tmp_path / "sx.db")
    app = create_app(db_path)
    app.config["WTF_CSRF_ENABLED"] = False
    store.init_db(db_path)
    pw_hash = auth.hash_password("sx-password")
    owner = store.create_user(db_path, "sx_owner", pw_hash)
    store.create_user(db_path, "sx_other", pw_hash)
    dataset_id = store.create_dataset(
        db_path, owner, "SX dataset", CONTRACT
    )
    return app, db_path, owner, dataset_id


def _login(client, username):
    resp = client.post(
        "/login", data={"username": username, "password": "sx-password"}
    )
    assert resp.status_code in (200, 302)


def test_route_map_group_rename_entry(tmp_path):
    app, _db, _owner, _ds = _seed(tmp_path)
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    matches = [
        r for r in rules if r.endpoint == "dataset_accept_group_rename"
    ]
    assert len(matches) == 1
    rule = matches[0]
    assert rule.rule == "/datasets/<int:dataset_id>/group-renames"
    assert rule.methods - {"HEAD", "OPTIONS"} == {"POST"}
    assert app.view_functions["dataset_accept_group_rename"] is (
        ack_routes.dataset_accept_group_rename
    )
    assert app.view_functions[
        "dataset_accept_group_rename"
    ].__module__ == "ack_routes"


def test_round_trip_anonymous_redirects_to_login(tmp_path):
    app, _db, _owner, dataset_id = _seed(tmp_path)
    client = app.test_client()
    resp = client.post(f"/datasets/{dataset_id}/group-renames", data={})
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_round_trip_other_users_dataset_404(tmp_path):
    app, _db, _owner, dataset_id = _seed(tmp_path)
    client = app.test_client()
    _login(client, "sx_other")
    resp = client.post(
        f"/datasets/{dataset_id}/group-renames",
        data={"action": "dismiss"},
    )
    assert resp.status_code == 404


def test_round_trip_unknown_action_400(tmp_path):
    app, _db, _owner, dataset_id = _seed(tmp_path)
    client = app.test_client()
    _login(client, "sx_owner")
    resp = client.post(
        f"/datasets/{dataset_id}/group-renames",
        data={"action": "bogus"},
    )
    assert resp.status_code == 400
    assert b"Pick accept, accept both, or dismiss." in resp.data


def test_round_trip_accept_both_without_amount_400(tmp_path):
    app, _db, _owner, dataset_id = _seed(tmp_path)
    client = app.test_client()
    _login(client, "sx_owner")
    resp = client.post(
        f"/datasets/{dataset_id}/group-renames",
        data={"action": "accept_both"},
    )
    assert resp.status_code == 400
    assert b"Pick how long both names stay" in resp.data
