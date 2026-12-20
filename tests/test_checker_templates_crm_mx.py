"""Track MX pins: CRM and audience vendor templates live in
checker_templates_crm."""

import copy
import pickle
import subprocess
import sys

import pytest

import checker
import checker_templates
import checker_templates_crm as leaf
from app import create_app

MOVED = ["_full_name_check", "_mailchimp_checks"]
GROUP_KEYS = [
    "salesforce-contacts", "salesforce-leads", "mailchimp-audience",
]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(checker_templates, name), name
        assert getattr(leaf, name) is getattr(checker, name), name
    import checker_templates_backoffice as backoffice

    for helper in ("_col", "_violation"):
        assert getattr(leaf, helper) is getattr(backoffice, helper), helper
        assert getattr(leaf, helper) is getattr(
            checker_templates, helper
        ), helper


def test_leaf_imports_without_checker_templates():
    code = (
        "import sys; import checker_templates_crm; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates_crm.CRM_TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "3"


def test_registry_deep_equality_and_order():
    templates = checker_templates.TEMPLATES
    assert len(templates) == 14
    assert list(templates)[3:6] == GROUP_KEYS
    for key in GROUP_KEYS:
        entry = templates[key]
        assert entry is leaf.CRM_TEMPLATES[key]
        plain = copy.deepcopy(
            {k: v for k, v in entry.items() if k != "checks"}
        )
        assert plain == copy.deepcopy(
            {k: v for k, v in leaf.CRM_TEMPLATES[key].items()
             if k != "checks"}
        )
        checks = entry["checks"]
        assert checks.__module__ == leaf.__name__
        if checks.__name__ != "checks":
            assert checks is getattr(leaf, checks.__name__)


def test_moved_checks_round_trip():
    out, count = checker_templates._mailchimp_checks(
        [{"Email Address": "noreply@example.com",
          "First Name": "A", "Last Name": "B"}]
    )
    assert [v["rule"] for v in out] == ["mailchimp_role_address"]
    assert count == 3
    out, _ = checker_templates._mailchimp_checks(
        [{"Email Address": "person@example.com",
          "First Name": "x" * 300, "Last Name": "B"}]
    )
    assert [v["rule"] for v in out] == ["mailchimp_text_length"]
    out, _ = checker_templates._mailchimp_checks(
        [{"Email Address": "person@example.com",
          "First Name": "A", "Last Name": "B"}]
    )
    assert out == []
    checks = checker_templates._full_name_check(
        "Contact Full Name", "First Name", "Last Name",
        "salesforce_full_name",
    )
    out, count = checks(
        [{"Contact Full Name": "A B", "First Name": "A", "Last Name": ""}]
    )
    assert [v["rule"] for v in out] == ["salesforce_full_name"]
    assert count == 1
    out, _ = checks([{"Contact Full Name": "A B"}])
    assert out == []
    assert pickle.loads(pickle.dumps(leaf._mailchimp_checks)) is (
        leaf._mailchimp_checks
    )
    old_path = pickle.loads(b"cchecker_templates\n_mailchimp_checks\n.")
    assert old_path is leaf._mailchimp_checks


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "mx.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return app.test_client()


def test_template_page_round_trip(client):
    page = client.get("/check/salesforce-contacts")
    assert page.status_code == 200
    assert "Salesforce" in page.get_data(as_text=True)
    page = client.get("/check/mailchimp-audience")
    assert page.status_code == 200
    assert "Mailchimp" in page.get_data(as_text=True)
    for key in GROUP_KEYS:
        assert client.get(f"/check/{key}").status_code == 200
