"""Track NQ pins: the NetSuite template group lives in
checker_templates_netsuite and is re-exported identically by
checker_templates_backoffice, checker_templates, and checker.
"""

import pickle
import subprocess
import sys

import checker
import checker_templates
import checker_templates_backoffice as backoffice
import checker_templates_netsuite as leaf

EXPECTED_ORDER = [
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


def test_moved_names_identity():
    assert backoffice._netsuite_checks is leaf._netsuite_checks
    assert checker_templates._netsuite_checks is leaf._netsuite_checks
    assert checker._netsuite_checks is leaf._netsuite_checks
    assert backoffice.NETSUITE_TEMPLATES is leaf.NETSUITE_TEMPLATES
    entry = leaf.NETSUITE_TEMPLATES["netsuite-journal"]
    assert backoffice.BACKOFFICE_TEMPLATES["netsuite-journal"] is entry
    assert checker_templates.TEMPLATES["netsuite-journal"] is entry
    assert entry["checks"] is leaf._netsuite_checks
    assert leaf._netsuite_checks.__module__ == "checker_templates_netsuite"


def test_leaf_isolation():
    code = (
        "import sys, checker_templates_netsuite; "
        "assert 'checker_templates_backoffice' not in sys.modules; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_registry_order_and_entry_fields():
    assert list(checker_templates.TEMPLATES) == EXPECTED_ORDER
    assert list(backoffice.BACKOFFICE_TEMPLATES) == [
        "netsuite-journal",
        "klaviyo-list",
        "square-items",
        "gusto-team-members",
    ]
    entry = checker_templates.TEMPLATES["netsuite-journal"]
    assert entry["name"] == "NetSuite journal entry import"
    assert entry["vendor"] == "NetSuite"
    assert entry["must_have"] == {"Account"}
    assert entry["source"].startswith("https://docs.oracle.com/")
    cols = [(c["name"], c["type"], c["required"]) for c in entry["columns"]]
    assert cols == [
        ("External ID", "string", False),
        ("Entry No.", "string", False),
        ("Date", "string", False),
        ("Memo", "string", False),
        ("Subsidiary", "string", False),
        ("Currency", "string", False),
        ("Posting Period", "string", False),
        ("Department", "string", False),
        ("Class", "string", False),
        ("Exchange Rate", "number", False),
        ("Account", "string", True),
        ("Debit", "number", False),
        ("Credit", "number", False),
        ("Name", "string", False),
        ("Location", "string", False),
    ]


def _row(external_id, debit="", credit="", account="1000"):
    return {
        "External ID": external_id,
        "Account": account,
        "Debit": debit,
        "Credit": credit,
    }


def test_netsuite_checks_round_trip():
    clean = [_row("E1", debit="100.00"), _row("E1", credit="100.00")]
    out, checks = leaf._netsuite_checks(clean)
    assert out == []
    assert checks == 4

    unbalanced = [_row("E2", debit="100.00"), _row("E2", credit="90.00")]
    out, _ = leaf._netsuite_checks(unbalanced)
    codes = [v["rule"] for v in out]
    assert codes == ["netsuite_balance"]

    single = [_row("E3", debit="50.00")]
    out, _ = leaf._netsuite_checks(single)
    codes = [v["rule"] for v in out]
    assert codes == ["netsuite_entry_lines", "netsuite_balance"]

    both = [_row("E4", debit="10.00", credit="10.00"), _row("E4", credit="5.00")]
    out, _ = leaf._netsuite_checks(both)
    codes = [v["rule"] for v in out]
    assert "netsuite_line" in codes


def test_pickle_by_leaf_and_old_paths():
    blob = pickle.dumps(leaf._netsuite_checks)
    assert pickle.loads(blob) is leaf._netsuite_checks
    old = b"cchecker_templates_backoffice\n_netsuite_checks\n."
    assert pickle.loads(old) is leaf._netsuite_checks


def test_template_page_round_trip(tmp_path):
    from app import create_app

    app = create_app(str(tmp_path / "nq.db"))
    client = app.test_client()
    resp = client.get("/check/netsuite-journal")
    assert resp.status_code == 200
    assert b"NetSuite journal entry import" in resp.data
