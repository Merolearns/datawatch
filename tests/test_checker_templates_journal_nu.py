"""Track NU pins: the QuickBooks Online journal template lives in
checker_templates_journal; checker_templates_core re-exports it."""

import copy
import pickle
import subprocess
import sys

import checker
import checker_templates
import checker_templates_core as core
import checker_templates_journal as leaf

MOVED = ("_journal_checks", "JOURNAL_TEMPLATES")

ORDER = [
    "shopify-products", "hubspot-contacts", "quickbooks-journal",
    "salesforce-contacts", "salesforce-leads", "mailchimp-audience",
    "woocommerce-products", "xero-manual-journals",
    "quickbooks-customers", "quickbooks-vendors", "netsuite-journal",
    "klaviyo-list", "square-items", "gusto-team-members",
]


def test_moved_names_identity():
    for name in MOVED:
        obj = getattr(leaf, name)
        assert getattr(core, name) is obj
    assert getattr(checker_templates, "_journal_checks") is (
        leaf._journal_checks
    )
    assert checker._journal_checks is leaf._journal_checks
    entry = checker_templates.TEMPLATES["quickbooks-journal"]
    assert entry is leaf.JOURNAL_TEMPLATES["quickbooks-journal"]
    assert entry["checks"] is leaf._journal_checks
    assert leaf._journal_checks.__module__ == "checker_templates_journal"


def test_leaf_isolation():
    code = (
        "import sys; import checker_templates_journal; "
        "assert 'checker_templates_core' not in sys.modules; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_registry_deep_equality_and_order():
    assert list(checker_templates.TEMPLATES) == ORDER
    assert list(core.CORE_TEMPLATES) == ORDER[:3]
    entry = checker_templates.TEMPLATES["quickbooks-journal"]
    expected = copy.deepcopy(leaf.JOURNAL_TEMPLATES["quickbooks-journal"])
    got = copy.deepcopy(entry)
    assert got.pop("checks") is leaf._journal_checks
    expected.pop("checks")
    assert got == expected


def test_journal_checks_round_trip():
    balanced = [
        {"Journal No.": "1", "Journal Date": "2026-01-05",
         "Account Name": "Office Supplies", "Debits": "100.00",
         "Credits": "", "Name": ""},
        {"Journal No.": "1", "Journal Date": "2026-01-05",
         "Account Name": "Cash", "Debits": "",
         "Credits": "100.00", "Name": ""},
    ]
    out, _ = leaf._journal_checks(balanced)
    assert out == []

    rows = [
        {"Journal No.": "2", "Journal Date": "Jan 5 2026",
         "Account Name": "Accounts Payable", "Debits": "50.00",
         "Credits": "50.00", "Name": ""},
    ]
    out, _ = leaf._journal_checks(rows)
    rules = [v["rule"] for v in out]
    assert "journal_date" in rules
    assert "journal_line" in rules
    assert "journal_name" in rules

    unbalanced = [
        {"Journal No.": "3", "Journal Date": "01/05/2026",
         "Account Name": "Rent", "Debits": "75.00",
         "Credits": "", "Name": ""},
    ]
    out, _ = leaf._journal_checks(unbalanced)
    assert [v["rule"] for v in out] == ["journal_balance"]


def test_pickle_by_leaf_and_old_path():
    blob = pickle.dumps(leaf._journal_checks)
    assert pickle.loads(blob) is leaf._journal_checks
    old_core = pickle.loads(b"cchecker_templates_core\n_journal_checks\n.")
    assert old_core is leaf._journal_checks
    old_top = pickle.loads(b"cchecker_templates\n_journal_checks\n.")
    assert old_top is leaf._journal_checks


def test_leaf_is_patch_target():
    seen = []
    real = leaf._violation

    def spy(*args):
        seen.append(args)
        return real(*args)

    leaf._violation = spy
    try:
        rows = [
            {"Journal No.": "4", "Journal Date": "not-a-date",
             "Account Name": "Rent", "Debits": "10.00",
             "Credits": "", "Name": ""},
        ]
        out, _ = leaf._journal_checks(rows)
    finally:
        leaf._violation = real
    assert seen and out


def test_template_page_round_trip(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "nu.db"))
    client = app.test_client()
    resp = client.get("/check/quickbooks-journal")
    assert resp.status_code == 200
    assert b"QuickBooks Online journal import" in resp.data
