"""Track QL pins: the check view and upload handler in the leaf.

The /check view and the _check_upload handler moved verbatim from
checker_routes.py into checker_check_routes.py. checker_routes
registers the route on its blueprint in its original position and
re-exports both names, and checker re-exports them onward, so
callers are unchanged. checker_check_routes is canonical for
patching these bodies; the bodies read core helpers through the
checker module at call time.
"""

import pickle
import subprocess
import sys

import pytest

import checker
import checker_check_routes as leaf
import checker_routes


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    from app import create_app

    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture()
def client(app):
    return app.test_client()


def test_check_identity_across_modules():
    assert checker_routes.check is leaf.check
    assert checker.check is leaf.check


def test_check_upload_identity_across_modules():
    assert checker_routes._check_upload is leaf._check_upload
    assert checker._check_upload is leaf._check_upload


def test_moved_names_live_in_leaf():
    assert leaf.check.__module__ == "checker_check_routes"
    assert leaf._check_upload.__module__ == "checker_check_routes"


def test_leaf_binds_gate_and_form_helpers_from_canonical_homes():
    import checker_gate
    import checker_save_routes

    assert leaf._admit is checker_gate._admit
    assert leaf._rate_limited is checker_gate._rate_limited
    assert leaf._release is checker_gate._release
    assert leaf._form_page is checker_save_routes._form_page


def test_leaf_reads_core_through_checker_module():
    # The leaf reaches checker through a lazy proxy (a module-level
    # import would close a fatal cycle); attributes resolve on the
    # real checker module at call time.
    assert leaf._core.run_check is checker.run_check
    assert leaf._core.read_upload is checker.read_upload
    assert leaf._core.CheckError is checker.CheckError


def test_import_routes_first_in_fresh_interpreter():
    code = (
        "import checker_routes;"
        "assert checker_routes.bp.name == 'checker';"
        "assert checker_routes._core.MAX_ROWS == 2000;"
        "import checker_check_routes as leaf;"
        "assert checker_routes.check is leaf.check"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_import_leaf_first_in_fresh_interpreter():
    code = (
        "import checker_check_routes as leaf;"
        "import checker_routes, checker;"
        "assert checker_routes.check is leaf.check;"
        "assert checker._check_upload is leaf._check_upload"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_import_checker_first_in_fresh_interpreter():
    code = (
        "import checker;"
        "import checker_check_routes as leaf;"
        "assert checker.check is leaf.check"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf.check)
    assert pickle.loads(blob) is leaf.check


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cchecker_routes\ncheck\n."
    assert pickle.loads(blob) is leaf.check
    blob = b"cchecker_routes\n_check_upload\n."
    assert pickle.loads(blob) is leaf._check_upload


def test_route_total_and_check_rule(app):
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    by_endpoint = {rule.endpoint: rule for rule in rules}
    rule = by_endpoint["checker.check"]
    assert rule.rule == "/check"
    assert "GET" in rule.methods and "POST" in rule.methods


def test_check_route_keeps_original_position(app):
    paths = [rule.rule for rule in app.url_map.iter_rules()]
    assert paths.index("/check") < paths.index("/check/<slug>")
    assert paths.index("/check") < paths.index("/examples")


def test_get_check_form(client):
    resp = client.get("/check")
    assert resp.status_code == 200


def test_paste_round_trip(client):
    resp = client.post(
        "/check", data={"paste_text": "name,age\nAda,36\nBob,41\n"}
    )
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("Cache-Control", "")


def test_upload_round_trip(client):
    resp = client.post(
        "/check",
        data={"file": (_csv_file(), "people.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200


def _csv_file():
    import io

    return io.BytesIO(b"name,age\nAda,36\n")


def test_file_and_paste_together_rejected(client):
    resp = client.post(
        "/check",
        data={
            "paste_text": "name,age\nAda,36\n",
            "file": (_csv_file(), "people.csv"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400


def test_empty_submission_rejected(client):
    resp = client.post("/check", data={})
    assert resp.status_code == 400
