"""Track EZ: shared route helpers live in one leaf module."""

import pathlib

import ack_routes
import builder_routes
import route_helpers
from app import create_app


def test_helper_identity_across_callers():
    assert ack_routes._issue_create_token is (
        route_helpers.issue_create_token)
    assert builder_routes._issue_create_token is (
        route_helpers.issue_create_token)
    assert builder_routes._resolve_create_token is (
        route_helpers.resolve_create_token)
    assert builder_routes._measurement_emit is (
        route_helpers.measurement_emit)
    assert builder_routes._secret_ring_kwargs is (
        route_helpers.secret_ring_kwargs)


def test_no_duplicate_definitions_remain():
    root = pathlib.Path(__file__).resolve().parent.parent
    for name in ("app.py", "ack_routes.py", "builder_routes.py"):
        text = (root / name).read_text()
        assert "def _issue_create_token" not in text, name
        assert "def _resolve_create_token" not in text, name
        assert "def _measurement_emit" not in text, name
        assert "def safe_emit" not in text, name


def test_token_round_trip_through_helpers(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    with app.test_request_context():
        from flask import session
        session["user_id"] = 7
        session["session_epoch"] = "e1"
        session["session_version"] = 2
        token = route_helpers.issue_create_token()
        assert route_helpers.valid_create_token(token) == token
        resolved, refused, unverified = (
            route_helpers.resolve_create_token(token))
        assert (resolved, refused, unverified) == (token, False, False)
        assert route_helpers.token_epoch() == "e1:2"


def test_measurement_emit_never_raises(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    with app.test_request_context():
        route_helpers.measurement_emit("ez_probe", {"ok": True})
