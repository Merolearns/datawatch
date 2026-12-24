"""Track NT pins: the per-request measurement context preparer.

The preparer moved from measurement_hooks.py into
measurement_context.py behind the make_context_preparer
factory (track NT). measurement_hooks builds it through the
factory, calls it from the before_request hook, and passes it
to the after-request handler factory, so these pins hold the
module identity, the leaf isolation, the factory pickle path,
the route table size, and a full round trip: a landing page
visit records exactly one bucketed page-view event carrying
the anonymous id hash the preparer set. Only bucketed values
are recorded; no file names, cell values, or emails.
"""

import json
import os
import pickle
import subprocess
import sys

import pytest

import measurement_context
import measurement_hooks

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def built_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "nt-pin-secret")
    import app as app_module

    return app_module.create_app(str(tmp_path / "nt.db"))


def test_module_identity_across_resident_and_leaf():
    assert measurement_hooks.measurement_context is measurement_context
    assert (
        measurement_hooks.make_context_preparer
        is measurement_context.make_context_preparer
    )


def test_factory_pickle_by_leaf_path():
    loaded = pickle.loads(pickle.dumps(measurement_context.make_context_preparer))
    assert loaded is measurement_context.make_context_preparer
    assert loaded.__module__ == "measurement_context"


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys; import measurement_context;"
        "assert 'measurement_hooks' not in sys.modules;"
        "assert 'app' not in sys.modules;"
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "isolated"


def test_preparer_reports_leaf_module(built_app):
    preparer = measurement_context.make_context_preparer(built_app)
    assert preparer.__module__ == "measurement_context"


def test_route_table_unchanged(built_app):
    endpoints = {rule.endpoint for rule in built_app.url_map.iter_rules()}
    assert len(endpoints) == 110
    assert "healthz" in endpoints
    assert "measurement_download" in endpoints


def test_round_trip_landing_records_bucketed_page_view(built_app):
    client = built_app.test_client()
    assert client.get("/healthz").get_json() == {"status": "ok"}
    resp = client.get("/")
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        anon = sess.get("measurement_anon")
    assert anon
    resp = client.get("/")
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("measurement_anon") == anon
    import events

    with events.connect(built_app.config["DB_PATH"]) as conn:
        rows = conn.execute(
            "SELECT properties_json, anon_id_hash FROM measurement_events"
            " WHERE event_type = 'checker_page_view'"
        ).fetchall()
    assert len(rows) == 2
    for properties_json, anon_id_hash in rows:
        props = json.loads(properties_json)
        assert set(props) == {
            "page",
            "template_slug",
            "referrer_class",
            "utm_source",
        }
        assert props["page"] == "landing"
        assert anon_id_hash
