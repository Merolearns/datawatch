"""Track OY pins: the /datasets/new GET branch lives in
builder_new_get; builder_new_routes.dataset_new stays the
registered view and delegates GET requests to the leaf
through the builder_new_get module object.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import pytest
from flask import session

import app as app_module
import builder_new_get
import builder_new_routes
import builder_routes
import checker
import store

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def app(tmp_path):
    db_path = str(tmp_path / "oy.db")
    flask_app = app_module.create_app(db_path)
    # The app creates tables lazily on first request; these
    # pins call the view directly, so init up front.
    store.init_db(db_path)
    return flask_app


def test_oy_leaf_identity():
    assert builder_new_routes.dataset_new_get is (
        builder_new_get.dataset_new_get)
    assert builder_new_get.dataset_new_get.__module__ == (
        "builder_new_get")


def test_oy_view_chain_identity():
    assert builder_routes.dataset_new is builder_new_routes.dataset_new
    assert builder_new_routes.dataset_new.__module__ == (
        "builder_new_routes")


def test_oy_leaf_isolation():
    code = (
        "import sys\n"
        "import builder_new_get\n"
        "assert 'builder_new_routes' not in sys.modules\n"
        "assert 'builder_routes' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr


def test_oy_pickle_leaf_path():
    loaded = pickle.loads(pickle.dumps(builder_new_get.dataset_new_get))
    assert loaded is builder_new_get.dataset_new_get


def test_oy_route_total_and_new_rule(app):
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    new_rules = [r for r in rules if r.rule == "/datasets/new"]
    assert len(new_rules) == 1
    assert new_rules[0].endpoint == "dataset_new"
    assert {"GET", "POST"} <= new_rules[0].methods


def _get(app, path):
    with app.test_request_context(path, method="GET"):
        session["user_id"] = 1
        session["username"] = "oy"
        return builder_new_get.dataset_new_get()


def test_oy_get_plain_round_trip(app):
    html, status = _get(app, "/datasets/new")
    assert status == 200
    assert isinstance(html, str) and html


def test_oy_get_unknown_example_round_trip(app):
    html, status = _get(app, "/datasets/new?example=no-such-example")
    assert status == 400
    assert "That example does not exist." in html


def test_oy_get_template_round_trip(app):
    slug = sorted(checker.TEMPLATES)[0]
    contract = checker.template_contract(slug, "full")
    assert contract is not None
    html, status = _get(app, f"/datasets/new?template={slug}")
    assert status == 200
    assert contract["name"] in html


def test_oy_get_unknown_template_round_trip(app):
    html, status = _get(app, "/datasets/new?template=no-such-template")
    assert status == 400
    assert "That template does not exist." in html


def test_oy_get_bad_variant_round_trip(app):
    slug = sorted(checker.TEMPLATES)[0]
    html, status = _get(
        app, f"/datasets/new?template={slug}&variant=sideways")
    assert status == 400
    assert "Pick the full template or required columns only." in html


def test_oy_get_dataset_limit_round_trip(app, monkeypatch):
    import datasets as datasets_module
    full = [object()] * datasets_module.MAX_DATASETS_PER_ACCOUNT
    monkeypatch.setattr(store, "list_datasets", lambda *a, **k: full)
    slug = sorted(checker.TEMPLATES)[0]
    html, status = _get(app, f"/datasets/new?template={slug}")
    assert status == 400
    assert "Dataset limit reached" in html


def test_oy_patch_seam_through_module_object(app, monkeypatch):
    sentinel = ("sentinel", 299)
    monkeypatch.setattr(
        builder_new_get, "dataset_new_get", lambda: sentinel)
    with app.test_request_context("/datasets/new", method="GET"):
        assert builder_new_routes.dataset_new() is sentinel


def test_oy_post_branch_stays_resident(app):
    with app.test_request_context(
            "/datasets/new", method="POST", data={}):
        session["user_id"] = 1
        session["username"] = "oy"
        html, status = builder_new_routes.dataset_new()
    assert status == 200
    assert isinstance(html, str) and html
