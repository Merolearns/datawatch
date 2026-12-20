"""Track MV pins: accounting vendor templates live in
checker_templates_accounting."""

import copy
import pickle
import subprocess
import sys

import pytest

import checker
import checker_templates
import checker_templates_accounting as leaf
from app import create_app

MOVED = ["_xero_checks", "_qbo_name_check"]
GROUP_KEYS = [
    "xero-manual-journals", "quickbooks-customers",
    "quickbooks-vendors",
]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(checker_templates, name), name
        assert getattr(leaf, name) is getattr(checker, name), name
    import checker_templates_backoffice as backoffice

    for helper in ("_col", "_num", "_parses", "_violation"):
        assert getattr(leaf, helper) is getattr(backoffice, helper), helper
        assert getattr(leaf, helper) is getattr(
            checker_templates, helper
        ), helper


def test_leaf_imports_without_checker_templates():
    code = (
        "import sys; import checker_templates_accounting; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates_accounting.ACCOUNTING_TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "3"


def test_registry_deep_equality_and_order():
    templates = checker_templates.TEMPLATES
    assert len(templates) == 14
    assert list(templates)[7:10] == GROUP_KEYS
    for key in GROUP_KEYS:
        entry = templates[key]
        assert entry is leaf.ACCOUNTING_TEMPLATES[key]
        plain = copy.deepcopy(
            {k: v for k, v in entry.items() if k != "checks"}
        )
        assert plain == copy.deepcopy(
            {k: v for k, v in leaf.ACCOUNTING_TEMPLATES[key].items()
             if k != "checks"}
        )
        checks = entry["checks"]
        assert checks.__module__ == leaf.__name__
        if checks.__name__ != "checks":
            assert checks is getattr(leaf, checks.__name__)


def test_moved_checks_round_trip():
    out, _ = checker_templates._xero_checks(
        [{"Narration": "", "Date": "", "AccountCode": "200",
          "Amount": "10"}]
    )
    assert out and all(v["severity"] == "error" for v in out)
    out, _ = checker_templates._xero_checks(
        [{"Narration": "J1", "Date": "Jan 05 2026",
          "AccountCode": "200", "Amount": "0"}]
    )
    assert not [v for v in out if v["rule"] == "xero_date"]
    out, _ = checker_templates._xero_checks(
        [{"Narration": "J1", "Date": "2026/01/05",
          "AccountCode": "200", "Amount": "0"}]
    )
    assert [v for v in out if v["rule"] == "xero_date"]
    out, checks = checker_templates._qbo_name_check("Customer")(
        [{"Customer": "Bad: Name"}]
    )
    assert out and checks == 2
    assert pickle.loads(pickle.dumps(leaf._xero_checks)) is (
        leaf._xero_checks
    )
    old_path = pickle.loads(b"cchecker_templates\n_xero_checks\n.")
    assert old_path is leaf._xero_checks


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "mv.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def test_template_page_round_trip(client):
    page = client.get("/check/xero-manual-journals")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Xero" in body
    for key in GROUP_KEYS:
        assert client.get(f"/check/{key}").status_code == 200
