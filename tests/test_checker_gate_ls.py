"""Track LS pins: the anonymous-check admission gate in a leaf module.

The gate group moved verbatim from checker_routes.py into
checker_gate.py: the per-session rate limit, the process-wide
concurrency and hourly admission gate, and the no-store response
hook. checker_routes re-exports every name identically and
registers _no_store on its blueprint, and checker re-exports them
from checker_routes, so callers are unchanged. checker_gate is
canonical for patching these names.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import checker
import checker_gate
import checker_routes
from app import create_app


MOVED = (
    "_rate_limited",
    "_gate",
    "_gate_lock",
    "_admit",
    "_release",
    "_no_store",
)


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(checker_routes, name) is getattr(checker_gate, name)
        assert getattr(checker, name) is getattr(checker_gate, name)


def test_leaf_does_not_import_checker_or_routes():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import checker_gate; "
        "assert 'checker' not in sys.modules; "
        "assert 'checker_routes' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_admit_release_round_trip(app):
    app.config["CHECKER_MAX_CONCURRENT"] = 2
    app.config["CHECKER_GLOBAL_HOURLY"] = 600
    with app.app_context():
        assert checker_gate._admit() is None
        assert checker_gate._admit() is None
        busy = checker_gate._admit()
        assert busy is not None and "busy" in busy
        checker_gate._release()
        assert checker_gate._admit() is None
        checker_gate._release()
        checker_gate._release()
        assert checker_gate._gate()["active"] == 0


def test_admit_hourly_cap_round_trip(app):
    app.config["CHECKER_MAX_CONCURRENT"] = 10
    app.config["CHECKER_GLOBAL_HOURLY"] = 2
    with app.app_context():
        assert checker_gate._admit() is None
        checker_gate._release()
        assert checker_gate._admit() is None
        checker_gate._release()
        capped = checker_gate._admit()
        assert capped is not None and "hourly limit" in capped


def test_rate_limited_round_trip(app):
    app.config["CHECKER_RATE_LIMIT"] = 2
    with app.test_request_context():
        assert checker_gate._rate_limited() is False
        assert checker_gate._rate_limited() is False
        assert checker_gate._rate_limited() is True


def test_no_store_hook_round_trip(client):
    resp = client.post("/check", data={"paste_text": "a,b\n1,2\n"})
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Pragma") == "no-cache"
    get_resp = client.get("/check")
    assert get_resp.headers.get("Cache-Control") != "no-store"


def test_moved_name_pickle_by_leaf_path():
    func = checker_gate._admit
    assert pickle.loads(pickle.dumps(func)) is func
