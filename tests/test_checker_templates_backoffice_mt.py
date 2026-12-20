"""Track MT pins: back-office vendor templates live in
checker_templates_backoffice."""

import copy
import pickle
import subprocess
import sys

import pytest

import checker
import checker_templates
import checker_templates_backoffice as leaf
from app import create_app

MOVED = [
    "_violation", "_col", "_num", "_parses", "_netsuite_checks",
    "_KLAVIYO_CONSENT", "_klaviyo_checks", "_square_checks",
    "_gusto_checks",
]
GROUP_KEYS = [
    "netsuite-journal", "klaviyo-list", "square-items",
    "gusto-team-members",
]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(checker_templates, name), name
        assert getattr(leaf, name) is getattr(checker, name), name


def test_leaf_imports_without_checker_templates():
    code = (
        "import sys; import checker_templates_backoffice; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates_backoffice.BACKOFFICE_TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "4"


def test_registry_deep_equality_and_order():
    templates = checker_templates.TEMPLATES
    assert len(templates) == 14
    assert list(templates)[-4:] == GROUP_KEYS
    for key in GROUP_KEYS:
        entry = templates[key]
        assert entry is leaf.BACKOFFICE_TEMPLATES[key]
        plain = copy.deepcopy(
            {k: v for k, v in entry.items() if k != "checks"}
        )
        assert plain == copy.deepcopy(
            {k: v for k, v in leaf.BACKOFFICE_TEMPLATES[key].items()
             if k != "checks"}
        )
        assert entry["checks"] is getattr(leaf, entry["checks"].__name__)


def test_moved_checks_round_trip():
    out, _ = checker_templates._gusto_checks(
        [{"Email": "not-an-email", "First name": "A", "Last name": "B",
          "Start date": "nope"}]
    )
    assert out and all(v["severity"] == "error" for v in out)
    out, _ = checker_templates._netsuite_checks(
        [{"Date": "2026-01-01", "Account": "Cash", "Debit": "10",
          "Credit": ""}]
    )
    assert out
    assert checker_templates._violation(1, "A", "r", "m", "v") == {
        "row": 1, "column": "A", "rule": "r", "severity": "error",
        "message": "m", "value": "v",
    }
    assert pickle.loads(pickle.dumps(leaf._square_checks)) is (
        leaf._square_checks
    )


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "mt.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def test_template_page_round_trip(client):
    page = client.get("/check/klaviyo-list")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Klaviyo" in body
    for key in GROUP_KEYS:
        assert client.get(f"/check/{key}").status_code == 200
