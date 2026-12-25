"""Track SF pins: builder page renderer lives in builder_infer_render.

The renderer and its template/example draft and error-target
helpers moved verbatim from builder_infer_routes into the
leaf; builder_infer_routes re-exports them identically and
keeps the dataset inference POST view resident.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import pytest
from flask import session

import app as app_module
import builder_infer_render as leaf
import builder_infer_routes as bir
import builder_new_get
import builder_new_routes
import builder_routes
import checker
import store_init

MOVED = (
    "_template_draft",
    "_example_draft",
    "_builder_error_target",
    "_render_dataset_new",
)


@pytest.fixture()
def application(tmp_path):
    db_path = str(tmp_path / "sf.db")
    store_init.init_db(db_path)
    return app_module.create_app(db_path=db_path)


def test_reexport_identity_resident():
    for name in MOVED:
        assert getattr(bir, name) is getattr(leaf, name), name


def test_reexport_identity_builder_routes():
    for name in MOVED:
        assert getattr(builder_routes, name) is getattr(leaf, name), name


def test_renderer_identity_new_routes():
    assert builder_new_get._render_dataset_new is leaf._render_dataset_new
    assert builder_new_routes._render_dataset_new is leaf._render_dataset_new


def test_module_home_leaf():
    for name in MOVED:
        assert getattr(leaf, name).__module__ == "builder_infer_render", name


def test_infer_view_stays_resident():
    assert bir.dataset_infer.__module__ == "builder_infer_routes"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import builder_infer_render; "
        "assert 'builder_infer_routes' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules; "
        "print(builder_infer_render._render_dataset_new.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "builder_infer_render"


def test_pickle_by_leaf_path():
    for name in ("_builder_error_target", "_render_dataset_new",
                 "_template_draft", "_example_draft"):
        fn = getattr(leaf, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn, name


def test_error_target_battery():
    prefill = [{"name": "sku"}, {"name": "qty"}, {"name": "sku"}]
    target = leaf._builder_error_target
    assert target(None, prefill) is None
    assert target("", prefill) is None
    assert target("Column 'sku' is listed twice", prefill) == "col-name-3"
    assert target("Column 'qty' is listed twice", prefill) == "col-name-2"
    assert target("sku: bad type", prefill) == "col-name-1"
    assert target("unknown: bad", prefill) is None
    assert target("Add at least one column please", prefill) == "add-col"
    assert target("The template could not be read", prefill) == "template_pick"
    assert target("That example is gone", prefill) == "example_pick"
    assert target("Upload one CSV to begin", prefill) == "inference_file"
    assert target("You inferred a lot of drafts", prefill) == "inference_file"
    assert target("Dataset name is taken", prefill) == "dataset_name"
    assert target("Something entirely different", prefill) is None


def test_template_and_example_drafts():
    slug = sorted(checker.TEMPLATES)[0]
    draft = leaf._template_draft(slug)
    assert draft["slug"] == slug
    assert draft["columns"] == len(checker.TEMPLATES[slug]["columns"])
    required = leaf._template_draft(slug, "required")
    assert required["variant"] == "required"
    assert required["variant_columns"] == required["required_columns"]
    assert leaf._template_draft("no-such-slug") is None
    ex_slug = sorted(checker.EXAMPLES)[0]
    ex = leaf._example_draft(ex_slug)
    assert ex["slug"] == ex_slug
    assert ex["columns"] == len(checker.EXAMPLES[ex_slug]["columns"])
    assert leaf._example_draft("no-such-slug") is None


def test_render_round_trip(application):
    with application.test_request_context():
        session["user_id"] = 1
        html, status = leaf._render_dataset_new()
        assert status == 200
        assert "dataset_name" in html
        html, status = leaf._render_dataset_new(
            error="Column 'sku' is listed twice",
            prefill=[{"name": "sku"}, {"name": "qty"}, {"name": "sku"}],
        )
        assert status == 200
        assert "col-name-3" in html


def test_infer_empty_round_trip(application):
    with application.test_request_context(
            "/datasets/new/infer", method="POST", data={}):
        session["user_id"] = 1
        resp, status = bir.dataset_infer()
        assert status == 400
        assert "Upload one" in resp


def test_infer_paste_round_trip(application):
    with application.test_request_context(
            "/datasets/new/infer", method="POST",
            data={"inference_text": "sku,qty\nA1,2\nB2,3\n",
                  "inference_name": ""}):
        session["user_id"] = 1
        resp, status = bir.dataset_infer()
        assert status == 200
        assert "inferred" in resp


def test_patch_leaf_does_not_rebind_resident(monkeypatch):
    original = leaf._render_dataset_new
    monkeypatch.setattr(leaf, "_render_dataset_new", lambda *a, **k: None)
    assert bir._render_dataset_new is original
    assert builder_routes._render_dataset_new is original


def test_patch_resident_governs_infer_view(application, monkeypatch):
    monkeypatch.setattr(
        bir, "_render_dataset_new", lambda **k: ("SENTINEL", 299))
    with application.test_request_context(
            "/datasets/new/infer", method="POST", data={}):
        session["user_id"] = 1
        assert bir.dataset_infer() == ("SENTINEL", 299)
