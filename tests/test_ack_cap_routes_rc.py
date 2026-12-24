"""Track RC pins: the acknowledgement aggregate-cap setter
bodies live in ack_cap_routes behind thin ack_routes wrappers
(the track EW module-home seam), with routes registered at
the original position."""

import os

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import pickle
import subprocess
import sys

import ack_cap_routes
import ack_routes
import auth
import dataset_render
import pilot
import store


def test_wrapper_seam():
    # The registered views stay in ack_routes (track EW module
    # pins); the bodies live in the leaf and the wrappers
    # delegate to them.
    assert ack_routes.dataset_set_ack_aggregate_cap.__module__ == (
        "ack_routes")
    assert ack_routes.dataset_set_ack_aggregate_deviation_cap.__module__ == (
        "ack_routes")
    assert ack_routes.dataset_set_ack_aggregate_cap is not (
        ack_cap_routes.dataset_set_ack_aggregate_cap)
    assert ack_routes.dataset_set_ack_aggregate_deviation_cap is not (
        ack_cap_routes.dataset_set_ack_aggregate_deviation_cap)


def test_module_home():
    assert ack_cap_routes.dataset_set_ack_aggregate_cap.__module__ == (
        "ack_cap_routes")
    assert ack_cap_routes.dataset_set_ack_aggregate_deviation_cap.__module__ == (
        "ack_cap_routes")


def test_leaf_collaborators_are_canonical():
    assert ack_cap_routes.store is store
    assert ack_cap_routes.render_dataset is dataset_render.render_dataset
    assert ack_routes.render_dataset is dataset_render.render_dataset


def test_leaf_isolation_subprocess():
    code = (
        "import ack_cap_routes, sys; "
        "print('ack_routes' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(ack_cap_routes.dataset_set_ack_aggregate_cap)
    assert pickle.loads(blob) is ack_cap_routes.dataset_set_ack_aggregate_cap


def test_old_path_pickle_resolves_to_wrapper():
    blob = b"cack_routes\ndataset_set_ack_aggregate_cap\n."
    assert pickle.loads(blob) is ack_routes.dataset_set_ack_aggregate_cap
    blob = b"cack_routes\ndataset_set_ack_aggregate_deviation_cap\n."
    assert pickle.loads(blob) is (
        ack_routes.dataset_set_ack_aggregate_deviation_cap)


def _make_app(tmp_path):
    import app as app_module

    db_path = str(tmp_path / "rc.db")
    store.init_db(db_path)
    flask_app = app_module.create_app(db_path)
    flask_app.config["TESTING"] = True
    flask_app.config["WTF_CSRF_ENABLED"] = False
    return flask_app, db_path


def _seed_user(db_path, username):
    user_id = store.create_user(
        db_path, username, auth.hash_password("pw-" + username))
    pilot.record_beta_acceptance(db_path, user_id, "hash", username)
    return user_id


def _seed_dataset(db_path, user_id):
    return store.create_dataset(
        db_path, user_id, "Cap dataset",
        {"columns": [{"name": "amount", "type": "number"}]})


def _login(client, username):
    return client.post(
        "/login", data={"username": username, "password": "pw-" + username})


def test_route_total_and_positions(tmp_path):
    flask_app, _db = _make_app(tmp_path)
    rules = list(flask_app.url_map.iter_rules())
    assert len(rules) == 110
    endpoints = [rule.endpoint for rule in rules]
    cap_at = endpoints.index("dataset_set_ack_aggregate_cap")
    dev_at = endpoints.index("dataset_set_ack_aggregate_deviation_cap")
    assert endpoints.index("dataset_set_acknowledgement_materiality") < cap_at
    assert cap_at < dev_at
    assert dev_at < endpoints.index("dataset_confirm_backfill")
    by_endpoint = {rule.endpoint: rule for rule in rules}
    assert flask_app.view_functions["dataset_set_ack_aggregate_cap"] is (
        ack_routes.dataset_set_ack_aggregate_cap)
    assert flask_app.view_functions[
        "dataset_set_ack_aggregate_deviation_cap"] is (
        ack_routes.dataset_set_ack_aggregate_deviation_cap)
    cap_rule = by_endpoint["dataset_set_ack_aggregate_cap"]
    assert cap_rule.rule == (
        "/datasets/<int:dataset_id>/warning-acknowledgements/aggregate-cap")
    assert "POST" in cap_rule.methods
    dev_rule = by_endpoint["dataset_set_ack_aggregate_deviation_cap"]
    assert dev_rule.rule == (
        "/datasets/<int:dataset_id>/warning-acknowledgements/"
        "aggregate-deviation-cap")
    assert "POST" in dev_rule.methods


def test_aggregate_cap_round_trip(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    user_id = _seed_user(db_path, "owner1")
    dataset_id = _seed_dataset(db_path, user_id)
    client = flask_app.test_client()
    _login(client, "owner1")
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": "5"})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(
        f"/datasets/{dataset_id}#warning-acknowledgements")
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["ack_aggregate_cap"] == 5
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": ""})
    assert resp.status_code == 302
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["ack_aggregate_cap"] is None


def test_aggregate_cap_invalid_is_400(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    user_id = _seed_user(db_path, "owner2")
    dataset_id = _seed_dataset(db_path, user_id)
    client = flask_app.test_client()
    _login(client, "owner2")
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": "0"})
    assert resp.status_code == 400
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": "abc"})
    assert resp.status_code == 400


def test_deviation_cap_round_trip(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    user_id = _seed_user(db_path, "owner3")
    dataset_id = _seed_dataset(db_path, user_id)
    client = flask_app.test_client()
    _login(client, "owner3")
    url = (
        f"/datasets/{dataset_id}/warning-acknowledgements/"
        "aggregate-deviation-cap")
    resp = client.post(url, data={"aggregate_deviation_cap": "2.5"})
    assert resp.status_code == 302
    dataset = store.get_dataset(db_path, dataset_id)
    assert dataset["ack_aggregate_deviation_cap"] == "2.5"
    resp = client.post(url, data={"aggregate_deviation_cap": "abc"})
    assert resp.status_code == 400


def test_non_owner_gets_404(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    owner_id = _seed_user(db_path, "owner4")
    _seed_user(db_path, "other4")
    dataset_id = _seed_dataset(db_path, owner_id)
    client = flask_app.test_client()
    _login(client, "other4")
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": "5"})
    assert resp.status_code == 404


def test_anonymous_redirects_to_login(tmp_path):
    flask_app, db_path = _make_app(tmp_path)
    user_id = _seed_user(db_path, "owner5")
    dataset_id = _seed_dataset(db_path, user_id)
    client = flask_app.test_client()
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": "5"})
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
