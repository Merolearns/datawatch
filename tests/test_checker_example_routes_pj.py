"""Track PJ pins: example gallery routes live in checker_example_routes.

The examples index, example page, and sample CSV download moved
verbatim from checker_routes.py into checker_example_routes.
checker_routes registers them on its blueprint in their original
position and re-exports every name identically, and checker
re-exports them from checker_routes, so callers are unchanged.
checker_example_routes is canonical for patching these views.
"""

import pickle
import subprocess
import sys

import pytest

import checker
import checker_example_routes
import checker_routes
import examples as examples_module
from app import create_app

NAMES = ("examples_index", "example_page", "example_sample")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    application = create_app(db_path=str(tmp_path / "test.db"))
    application.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with application.test_client() as test_client:
        yield test_client


def test_identity_across_chain():
    for name in NAMES:
        assert getattr(checker_example_routes, name) is getattr(
            checker_routes, name
        ), name
        assert getattr(checker_routes, name) is getattr(checker, name), name


def test_shared_objects_identity():
    assert checker_example_routes.EXAMPLES is examples_module.EXAMPLES
    assert checker_example_routes.EXAMPLES is checker.EXAMPLES
    assert checker_example_routes._form_page is checker_routes._form_page
    assert checker_example_routes.public_base is checker_routes.public_base


def test_leaf_isolation():
    code = (
        "import checker_example_routes, sys; "
        "assert 'checker' not in sys.modules; "
        "assert 'checker_routes' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_leaf_path():
    for name in NAMES:
        fn = getattr(checker_example_routes, name)
        assert fn.__module__ == "checker_example_routes"
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_pickle_old_path_resolves():
    for name in NAMES:
        blob = ("cchecker_routes\n%s\n." % name).encode()
        assert pickle.loads(blob) is getattr(checker_example_routes, name)


def test_route_total(client):
    rules = list(client.application.url_map.iter_rules())
    assert len(rules) == 110


def test_route_order_and_endpoints(client):
    rules = list(client.application.url_map.iter_rules())
    endpoints = [rule.endpoint for rule in rules]
    start = endpoints.index("checker.examples_index")
    assert endpoints[start:start + 3] == [
        "checker.examples_index",
        "checker.example_page",
        "checker.example_sample",
    ]
    assert endpoints[start + 3] == "checker.save"
    by_endpoint = {rule.endpoint: rule for rule in rules}
    assert by_endpoint["checker.examples_index"].rule == "/examples"
    assert by_endpoint["checker.example_page"].rule == "/examples/<slug>"
    assert (
        by_endpoint["checker.example_sample"].rule
        == "/examples/<slug>/sample.csv"
    )
    for endpoint in (
        "checker.examples_index",
        "checker.example_page",
        "checker.example_sample",
    ):
        assert by_endpoint[endpoint].methods == {"GET", "HEAD", "OPTIONS"}


def test_examples_index_round_trip(client):
    resp = client.get("/examples")
    assert resp.status_code == 200
    slug = next(iter(examples_module.EXAMPLES))
    assert ("/examples/" + slug).encode() in resp.data


def test_example_page_round_trip(client):
    slug = next(iter(examples_module.EXAMPLES))
    assert client.get("/examples/" + slug).status_code == 200
    assert client.get("/examples/not-a-real-example").status_code == 404


def test_example_sample_round_trip(client):
    slug = next(iter(examples_module.EXAMPLES))
    resp = client.get("/examples/%s/sample.csv" % slug)
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert resp.headers["Content-Disposition"] == (
        'attachment; filename="%s-sample.csv"' % slug
    )
    assert resp.data == examples_module.EXAMPLES[slug]["sample"].encode()
    assert (
        client.get("/examples/not-a-real-example/sample.csv").status_code
        == 404
    )


def test_check_post_no_store_unchanged(client):
    resp = client.post(
        "/check",
        data={"paste_text": "a,b\n1,2\n"},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["Pragma"] == "no-cache"
