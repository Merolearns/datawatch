"""Track GF pins: vendor templates live in checker_templates."""

import subprocess
import sys

import checker
import checker_templates

NAMES = [
    "_col", "TF", "_violation", "_shopify_checks", "_num",
    "_journal_checks", "_full_name_check", "_mailchimp_checks",
    "_WOO_TYPES", "_woocommerce_checks", "_xero_checks", "_parses",
    "_qbo_name_check", "_netsuite_checks", "_KLAVIYO_CONSENT",
    "_klaviyo_checks", "_square_checks", "_gusto_checks", "TEMPLATES",
]


def test_identity_across_checker_and_leaf():
    for name in NAMES:
        assert getattr(checker, name) is getattr(checker_templates, name), name


def test_leaf_imports_without_checker():
    code = (
        "import sys; import checker_templates; "
        "assert 'checker' not in sys.modules; "
        "print(len(checker_templates.TEMPLATES))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "14"


def test_template_registry_round_trip():
    assert len(checker.TEMPLATES) == 14
    contract = checker.template_contract(next(iter(checker.TEMPLATES)))
    assert contract["columns"]


def test_vendor_checks_round_trip():
    out, _ = checker._journal_checks(
        [{"Journal Date": "2026-01-01", "Journal No.": "1",
          "Account": "Cash", "Debits": "10", "Credits": ""}]
    )
    assert isinstance(out, list)
    assert checker._violation(1, "A", "r", "m", "v")["severity"] == "error"
