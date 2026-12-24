"""Track NO pins: the Klaviyo template group lives in
checker_templates_klaviyo and is re-exported identically through
checker_templates_backoffice, checker_templates, and checker.
"""

import subprocess
import sys

import checker
import checker_templates
import checker_templates_backoffice as backoffice
import checker_templates_klaviyo as leaf


def test_moved_names_identical_across_modules():
    assert leaf._klaviyo_checks is backoffice._klaviyo_checks
    assert leaf._klaviyo_checks is checker_templates._klaviyo_checks
    assert leaf._klaviyo_checks is checker._klaviyo_checks
    assert leaf._KLAVIYO_CONSENT is backoffice._KLAVIYO_CONSENT
    assert leaf._KLAVIYO_CONSENT is checker_templates._KLAVIYO_CONSENT
    assert leaf._KLAVIYO_CONSENT is checker._KLAVIYO_CONSENT
    assert backoffice.KLAVIYO_TEMPLATES is leaf.KLAVIYO_TEMPLATES
    assert leaf._klaviyo_checks.__module__ == "checker_templates_klaviyo"


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import checker_templates_klaviyo\n"
        "assert 'checker_templates_backoffice' not in sys.modules\n"
        "assert 'checker_templates' not in sys.modules\n"
        "assert 'checker' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_registry_order_and_klaviyo_entry():
    assert list(backoffice.BACKOFFICE_TEMPLATES) == [
        "netsuite-journal",
        "klaviyo-list",
        "square-items",
        "gusto-team-members",
    ]
    assert list(checker_templates.TEMPLATES) == [
        "shopify-products",
        "hubspot-contacts",
        "quickbooks-journal",
        "salesforce-contacts",
        "salesforce-leads",
        "mailchimp-audience",
        "woocommerce-products",
        "xero-manual-journals",
        "quickbooks-customers",
        "quickbooks-vendors",
        "netsuite-journal",
        "klaviyo-list",
        "square-items",
        "gusto-team-members",
    ]
    entry = checker_templates.TEMPLATES["klaviyo-list"]
    assert entry is leaf.KLAVIYO_TEMPLATES["klaviyo-list"]
    assert entry["name"] == "Klaviyo list import"
    assert entry["vendor"] == "Klaviyo"
    assert entry["summary"] == "Check a Klaviyo list CSV before you import it."
    assert (
        entry["source"]
        == "https://help.klaviyo.com/hc/en-us/articles/115005251128"
    )
    assert entry["must_have"] == set()
    assert entry["checks"] is leaf._klaviyo_checks
    assert [c["name"] for c in entry["columns"]] == [
        "Email",
        "Email Address",
        "Phone Number",
        "External ID",
        "First Name",
        "Last Name",
        "Email Marketing Consent",
        "SMS Marketing Consent",
        "SMS Transactional Consent",
        "Email Marketing Consent Timestamp",
    ]


def test_klaviyo_checks_round_trip():
    rows = [
        {
            "Email": "a@example.com",
            "Email Marketing Consent": "Subscribed",
            "Email Marketing Consent Timestamp": "2024-01-02 03:04:05",
        },
        {"Email": "A@example.com"},
        {"Email": "", "Email Marketing Consent": "Bogus"},
        {"Phone Number": "555-0100", "SMS Marketing Consent": "Subscribed"},
    ]
    out, checks = leaf._klaviyo_checks(rows)
    rules = [v["rule"] for v in out]
    assert "klaviyo_duplicate" in rules
    assert "klaviyo_consent" in rules
    assert "klaviyo_consent_identifier" in rules
    assert checks > 0
    clean, _ = leaf._klaviyo_checks([{"Email": "one@example.com"}])
    assert clean == []
    no_ids, _ = leaf._klaviyo_checks([{"First Name": "Sam"}])
    assert [v["rule"] for v in no_ids] == ["klaviyo_identifier"]


def test_klaviyo_template_page_round_trip(tmp_path):
    import app as app_module

    flask_app = app_module.create_app(str(tmp_path / "page.db"))
    client = flask_app.test_client()
    response = client.get("/check/klaviyo-list")
    assert response.status_code == 200
    assert b"Klaviyo" in response.data
