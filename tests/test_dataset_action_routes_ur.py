"""Track UR pins: dataset action views in dataset_action_routes.

The schedule, alert-rules, and add-allowed-value POST view
bodies live in dataset_action_routes; dataset_detail_routes
keeps thin wrappers under the original names because a
pre-existing pin holds the registered views' module home
there. These pins hold the identity chain, the module-object
delegation in both directions, the collaborator patch seam
through the resident, and the end-to-end behavior of all
three forms.
"""

import copy
import pickle
import subprocess
import sys

import pytest

import builder_forms
import builder_routes
import dataset_action_routes
import dataset_detail_routes
import store
from app import create_app

VIEWS = ("dataset_schedule", "dataset_alert_rules", "dataset_add_allowed_value")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    db_path = str(tmp_path / "ur.db")
    store.init_db(db_path)
    app = create_app(db_path=db_path)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    resp = client.post(
        "/register",
        data={
            "username": "ur-owner",
            "password": "ur-password-1",
            "accept_beta": "1",
            "accept_limits": "1",
        },
    )
    assert resp.status_code in (200, 302)
    user = store.get_user(db_path, "ur-owner")
    dataset_id = store.create_dataset(
        db_path,
        user["id"],
        "ur orders",
        copy.deepcopy(builder_forms.ORDERS_CONTRACT),
    )
    return db_path, client, user["id"], dataset_id


def test_leaf_module_homes():
    for name in VIEWS:
        assert getattr(dataset_action_routes, name).__module__ == (
            "dataset_action_routes"
        )


def test_resident_wrapper_module_homes():
    for name in VIEWS:
        assert getattr(dataset_detail_routes, name).__module__ == (
            "dataset_detail_routes"
        )


def test_builder_identity_chain():
    for name in VIEWS:
        assert getattr(builder_routes, name) is getattr(
            dataset_detail_routes, name
        )


def test_leaf_routes_binding_is_resident():
    assert dataset_action_routes._routes is dataset_detail_routes


def test_valid_intervals_stays_resident():
    assert dataset_detail_routes.VALID_INTERVALS == (15, 60, 360, 1440)
    assert dataset_action_routes._routes.VALID_INTERVALS is (
        dataset_detail_routes.VALID_INTERVALS
    )


def test_wrapper_delegates_through_leaf_module_object(monkeypatch):
    seen = {}

    def fake(dataset_id):
        seen["dataset_id"] = dataset_id
        return "sentinel"

    monkeypatch.setattr(dataset_action_routes, "dataset_schedule", fake)
    assert dataset_detail_routes.dataset_schedule(77) == "sentinel"
    assert seen["dataset_id"] == 77


def test_pickle_by_leaf_and_resident_paths():
    for name in VIEWS:
        leaf_fn = getattr(dataset_action_routes, name)
        assert pickle.loads(pickle.dumps(leaf_fn, protocol=2)) is leaf_fn
        resident_fn = getattr(dataset_detail_routes, name)
        assert pickle.loads(pickle.dumps(resident_fn, protocol=2)) is resident_fn


def test_leaf_import_isolation_subprocess():
    code = (
        "import sys; import dataset_action_routes; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_both_import_orders_subprocess():
    for first, second in (
        ("dataset_detail_routes", "dataset_action_routes"),
        ("dataset_action_routes", "dataset_detail_routes"),
    ):
        code = (
            f"import {first}; import {second}; "
            "import dataset_action_routes, dataset_detail_routes; "
            "assert dataset_action_routes._routes is dataset_detail_routes; "
            "print('ok')"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True
        )
        assert out.returncode == 0, out.stderr
        assert "ok" in out.stdout


def test_schedule_round_trip(env):
    db_path, client, _user_id, dataset_id = env
    resp = client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "60", "enabled": "on"},
    )
    assert resp.status_code == 302
    schedule = store.get_schedule(db_path, dataset_id)
    assert schedule["interval_minutes"] == 60
    assert schedule["enabled"] == 1


def test_schedule_invalid_interval_rerenders(env):
    db_path, client, _user_id, dataset_id = env
    resp = client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "45", "enabled": "on"},
    )
    assert resp.status_code == 200
    assert b"Pick a valid interval." in resp.data
    assert store.get_schedule(db_path, dataset_id) is None


def test_schedule_intervals_patch_governs_leaf(env, monkeypatch):
    db_path, client, _user_id, dataset_id = env
    monkeypatch.setattr(dataset_detail_routes, "VALID_INTERVALS", (45,))
    resp = client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "45", "enabled": "on"},
    )
    assert resp.status_code == 302
    schedule = store.get_schedule(db_path, dataset_id)
    assert schedule["interval_minutes"] == 45


def test_alert_rules_round_trip(env):
    db_path, client, _user_id, dataset_id = env
    resp = client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"score_below": "90", "errors_above": "3", "warnings_above": ""},
    )
    assert resp.status_code == 302
    rules = store.get_alert_rules(db_path, dataset_id)
    assert rules["score_below"] == 90.0
    assert rules["errors_above"] == 3
    assert rules["warnings_above"] is None


def test_alert_rules_bad_score_rerenders(env):
    _db_path, client, _user_id, dataset_id = env
    resp = client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"score_below": "banana"},
    )
    assert resp.status_code == 200
    assert b"Score threshold must be a number between 0 and 100." in resp.data


def test_alert_rules_negative_errors_rerenders(env):
    _db_path, client, _user_id, dataset_id = env
    resp = client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"errors_above": "-2"},
    )
    assert resp.status_code == 200
    assert b"Error threshold must be a whole number of 0 or more." in resp.data


def test_allowed_value_error_path(env):
    _db_path, client, _user_id, dataset_id = env
    resp = client.post(
        f"/datasets/{dataset_id}/allowed-values",
        data={"column": "status", "value": "bogus", "run_id": ""},
    )
    # No run exists, so the store refuses and the view re-renders
    # with the error at 400, or redirects if the value was accepted.
    assert resp.status_code in (302, 400)


def test_registered_view_reaches_patched_leaf(env, monkeypatch):
    _db_path, client, _user_id, dataset_id = env

    def fake(dataset_id):
        return ("leaf-patched", 418)

    monkeypatch.setattr(dataset_action_routes, "dataset_schedule", fake)
    resp = client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "60", "enabled": "on"},
    )
    assert resp.status_code == 418
    assert b"leaf-patched" in resp.data


def test_other_user_refused(env):
    db_path, _client, _user_id, dataset_id = env
    app = create_app(db_path=db_path)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    other = app.test_client()
    resp = other.post(
        "/register",
        data={
            "username": "ur-other",
            "password": "ur-password-2",
            "accept_beta": "1",
            "accept_limits": "1",
        },
    )
    assert resp.status_code in (200, 302)
    for suffix in ("schedule", "alert-rules", "allowed-values"):
        resp = other.post(f"/datasets/{dataset_id}/{suffix}", data={})
        assert resp.status_code == 404


def test_route_map_count_and_endpoints(env):
    db_path, _client, _user_id, _dataset_id = env
    app = create_app(db_path=db_path)
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    endpoints = [rule.endpoint for rule in rules]
    for name in VIEWS:
        assert endpoints.count(name) == 1


def test_leaf_bodies_never_bind_through_routes():
    # Every _routes.<collaborator> access in the leaf bodies is a
    # load, never a store or delete, so the leaf can never mutate
    # the resident namespace the way a bare assignment in the
    # inline originals would have bound a local.
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(dataset_action_routes))
    loads = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(
            node.value, ast.Name
        ) and node.value.id == "_routes":
            assert isinstance(node.ctx, ast.Load), ast.dump(node)
            loads += 1
    assert loads > 30


def test_leaf_collaborator_patch_does_not_govern(env, monkeypatch):
    # The leaf binds no collaborators of its own; setting one on
    # the leaf module is a no-op. Collaborators are patched only
    # on dataset_detail_routes (see the intervals pin above).
    db_path, client, _user_id, dataset_id = env
    monkeypatch.setattr(
        dataset_action_routes, "VALID_INTERVALS", (45,), raising=False
    )
    resp = client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "60", "enabled": "on"},
    )
    assert resp.status_code == 302
    assert store.get_schedule(db_path, dataset_id)["interval_minutes"] == 60
    resp = client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "45", "enabled": "on"},
    )
    assert resp.status_code == 200
    assert b"Pick a valid interval." in resp.data


def test_wrapper_metadata_and_signature():
    import inspect

    for name in VIEWS:
        wrapper = getattr(dataset_detail_routes, name)
        leaf_fn = getattr(dataset_action_routes, name)
        assert wrapper.__qualname__ == name
        assert wrapper.__name__ == name
        assert not hasattr(wrapper, "__wrapped__")
        assert inspect.signature(wrapper) == inspect.signature(leaf_fn)
        assert list(inspect.signature(wrapper).parameters) == ["dataset_id"]
