"""Track IQ pins: public info pages live in public_pages."""

import subprocess
import sys

import pytest

import checker
import checker_routes
import public_pages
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
    "_DEFAULT_PUBLIC_HOSTS", "_PUBLIC_HOSTNAME", "_public_base_context",
    "_public_urls", "accessibility_page", "api_docs", "changelog_page",
    "public_base", "robots", "sitemap",
]


def test_identity_across_modules():
    for name in NAMES:
        assert getattr(public_pages, name) is getattr(checker_routes, name), name
        assert getattr(public_pages, name) is getattr(checker, name), name
    assert public_pages._DEFAULT_PUBLIC_HOSTS == (
        "datawatch.40.160.149.104.nip.io,localhost,127.0.0.1"
    )


def test_leaf_imports_first_without_cycle():
    code = (
        "import public_pages; "
        "assert public_pages.TEMPLATES; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "ok"


def test_public_page_routes_registered(client):
    rules = [
        (rule.endpoint, rule.rule)
        for rule in client.application.url_map.iter_rules()
    ]
    for expected in [
        ("checker.api_docs", "/api-docs"),
        ("checker.accessibility_page", "/accessibility"),
        ("checker.changelog_page", "/changelog"),
        ("checker.robots", "/robots.txt"),
        ("checker.sitemap", "/sitemap.xml"),
    ]:
        assert expected in rules
    assert len(rules) == 110
    views = client.application.view_functions
    assert views["checker.api_docs"].__module__ == "public_pages"
    assert views["checker.sitemap"].__module__ == "public_pages"


def test_public_pages_round_trip(client):
    for path in ("/api-docs", "/accessibility", "/changelog"):
        assert client.get(path).status_code == 200, path
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert b"Sitemap: https://localhost/sitemap.xml" in robots.data
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    assert "https://localhost/api-docs" in sitemap
    assert "https://localhost/changelog" in sitemap
