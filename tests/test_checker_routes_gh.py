"""Track GH pins: public checker routes live in checker_routes."""

import subprocess
import sys

import pytest

import checker
import checker_routes
from app import create_app


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def client(app):
    return app.test_client()

NAMES = [
    "_DEFAULT_PUBLIC_HOSTS", "_PUBLIC_HOSTNAME", "_admit",
    "_check_upload", "_create_dataset", "_form_page", "_gate",
    "_gate_lock", "_no_store", "_public_base_context", "_public_urls",
    "_rate_limited", "_release", "accessibility_page", "api_docs",
    "changelog_page", "check", "claim_pending_contract", "example_page",
    "example_sample", "examples_index", "landing", "public_base",
    "robots", "save", "sitemap", "template_page",
]


def test_identity_across_checker_and_leaf():
    assert checker.bp is checker_routes.bp
    assert checker.bp.name == "checker"
    for name in NAMES:
        assert getattr(checker, name) is getattr(checker_routes, name), name


def test_leaf_imports_first_without_cycle():
    code = (
        "import checker_routes; "
        "assert checker_routes.bp.name == 'checker'; "
        "assert checker_routes._core.MAX_ROWS == 2000; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "ok"


def test_checker_routes_registered(client):
    rules = {
        (rule.endpoint, rule.rule)
        for rule in client.application.url_map.iter_rules()
    }
    expected = {
        ("checker.check", "/check"),
        ("checker.template_page", "/check/<slug>"),
        ("checker.examples_index", "/examples"),
        ("checker.example_page", "/examples/<slug>"),
        ("checker.example_sample", "/examples/<slug>/sample.csv"),
        ("checker.save", "/check/save"),
        ("checker.api_docs", "/api-docs"),
        ("checker.accessibility_page", "/accessibility"),
        ("checker.changelog_page", "/changelog"),
        ("checker.robots", "/robots.txt"),
        ("checker.sitemap", "/sitemap.xml"),
    }
    assert expected <= rules
    assert len(list(client.application.url_map.iter_rules())) == 110


def test_public_pages_round_trip(client):
    assert client.get("/check").status_code == 200
    assert client.get("/examples").status_code == 200
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert b"Sitemap:" in robots.data
    assert client.get("/check/no-such-template").status_code == 404
