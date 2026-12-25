"""Track SB pins: the accounting template row checks live in
checker_templates_accounting_checks.

The Xero journal checks and the QuickBooks name check factory
moved out of checker_templates_accounting into the leaf. The
track MV pins hold the check functions' module home on
checker_templates_accounting, so the registry module keeps thin
wrappers under the original names that delegate to the leaf
through its module object; patching the leaf therefore governs
the wrappers. These pins hold the identity chains, the module
homes, the registry wiring, the leaf isolation, the pickle paths,
the exact check behavior, and the patch seams. The factory's
returned closures were never picklable, so the pickle pins cover
the named module-level functions only.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import checker
import checker_templates
import checker_templates_accounting as accounting
import checker_templates_accounting_checks as leaf
import checker_templates_backoffice as backoffice

ROOT = Path(__file__).resolve().parent.parent

XERO_ROWS = [
    {"Narration": "Sale", "Date": "Jan 05 2026", "AccountCode": "200",
     "Amount": "100.00", "TrackingName1": "Region", "TrackingOption1": ""},
    {"Narration": "", "Date": "", "AccountCode": "400",
     "Amount": "-100.00", "TrackingName1": "", "TrackingOption1": ""},
    {"Narration": "", "Date": "not a date", "AccountCode": "200",
     "Amount": "50.00", "TrackingName1": "", "TrackingOption1": "East"},
    {"Narration": "Second", "Date": "02/03/2026", "AccountCode": "400",
     "Amount": "-40.00", "TrackingName1": "", "TrackingOption1": ""},
]

XERO_EXPECTED = [
    {"row": 1, "column": "TrackingName1", "rule": "xero_tracking_pair",
     "severity": "error",
     "message": "TrackingName1 and TrackingOption1 must be filled together",
     "value": "Region"},
    {"row": 3, "column": "Narration", "rule": "xero_journal_head",
     "severity": "error",
     "message": "The first row of a journal needs a Narration", "value": ""},
    {"row": 3, "column": "Date", "rule": "xero_date", "severity": "error",
     "message": "Date must be mmm dd yyyy or mm/dd/yyyy",
     "value": "not a date"},
    {"row": 3, "column": "TrackingName1", "rule": "xero_tracking_pair",
     "severity": "error",
     "message": "TrackingName1 and TrackingOption1 must be filled together",
     "value": ""},
    {"row": 3, "column": "Amount", "rule": "xero_balance",
     "severity": "error",
     "message": "Journal is unbalanced: signed Amount lines sum to 50.00, "
                "debits positive and credits negative", "value": "50.00"},
    {"row": 4, "column": "Amount", "rule": "xero_balance",
     "severity": "error",
     "message": "Journal is unbalanced: signed Amount lines sum to -40.00, "
                "debits positive and credits negative", "value": "-40.00"},
]

QBO_ROWS = [
    {"Customer": "Acme Inc"},
    {"Customer": "Bad:Name"},
    {"Customer": 'Bad "Name"'},
    {"Customer": "x" * 101},
    {"Customer": ""},
]

QBO_EXPECTED = [
    {"row": 2, "column": "Customer", "rule": "quickbooks_name_chars",
     "severity": "error",
     "message": "Customer names cannot contain a colon or quotation mark",
     "value": "Bad:Name"},
    {"row": 3, "column": "Customer", "rule": "quickbooks_name_chars",
     "severity": "error",
     "message": "Customer names cannot contain a colon or quotation mark",
     "value": 'Bad "Name"'},
    {"row": 4, "column": "Customer", "rule": "quickbooks_name_length",
     "severity": "error",
     "message": "Customer names are limited to 100 characters",
     "value": "x" * 80},
]


def test_facade_identity_chain():
    assert accounting._xero_checks is checker_templates._xero_checks
    assert accounting._xero_checks is checker._xero_checks
    assert accounting._qbo_name_check is checker_templates._qbo_name_check
    assert accounting._qbo_name_check is checker._qbo_name_check


def test_leaf_functions_are_the_bodies_behind_the_wrappers():
    assert leaf._xero_checks is not accounting._xero_checks
    assert leaf._qbo_name_check is not accounting._qbo_name_check


def test_module_homes():
    assert accounting._xero_checks.__module__ == (
        "checker_templates_accounting"
    )
    assert accounting._qbo_name_check.__module__ == (
        "checker_templates_accounting"
    )
    assert accounting._qbo_name_check("Customer").__module__ == (
        "checker_templates_accounting"
    )
    assert leaf._xero_checks.__module__ == (
        "checker_templates_accounting_checks"
    )
    assert leaf._qbo_name_check.__module__ == (
        "checker_templates_accounting_checks"
    )
    assert leaf._qbo_name_check("Customer").__module__ == (
        "checker_templates_accounting_checks"
    )


def test_helper_bindings_are_the_shared_objects():
    assert leaf._violation is accounting._violation is backoffice._violation
    assert leaf._num is accounting._num is backoffice._num
    assert leaf._parses is accounting._parses is backoffice._parses


def test_registry_wiring():
    entry = accounting.ACCOUNTING_TEMPLATES["xero-manual-journals"]
    assert entry["checks"] is accounting._xero_checks
    assert entry["checks"].__module__ == "checker_templates_accounting"
    assert checker_templates.TEMPLATES["xero-manual-journals"] is entry
    for slug in ("quickbooks-customers", "quickbooks-vendors"):
        entry = accounting.ACCOUNTING_TEMPLATES[slug]
        assert entry["checks"].__module__ == "checker_templates_accounting"
        assert checker_templates.TEMPLATES[slug] is entry


def test_registry_qbo_entries_behave_like_leaf_factory():
    for slug, column in (
        ("quickbooks-customers", "Customer"),
        ("quickbooks-vendors", "Vendor"),
    ):
        entry = accounting.ACCOUNTING_TEMPLATES[slug]
        rows = [{column: "Bad:Name"}, {column: "Fine Name"}]
        assert entry["checks"]([dict(r) for r in rows]) == (
            leaf._qbo_name_check(column)(rows)
        )


def test_leaf_import_isolated():
    code = (
        "import sys; import checker_templates_accounting_checks; "
        "assert 'checker_templates_accounting' not in sys.modules; "
        "assert 'checker_templates' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    for fn in (leaf._xero_checks, leaf._qbo_name_check):
        blob = pickle.dumps(fn, protocol=2)
        assert pickle.loads(blob) is fn


def test_pickle_by_facade_path():
    for fn in (accounting._xero_checks, accounting._qbo_name_check):
        blob = pickle.dumps(fn, protocol=2)
        assert pickle.loads(blob) is fn


def test_xero_round_trip_exact():
    out, checks = leaf._xero_checks([dict(r) for r in XERO_ROWS])
    assert checks == 11
    assert out == XERO_EXPECTED


def test_xero_round_trip_through_wrapper_matches_leaf():
    leaf_out = leaf._xero_checks([dict(r) for r in XERO_ROWS])
    wrapper_out = accounting._xero_checks([dict(r) for r in XERO_ROWS])
    assert wrapper_out == leaf_out


def test_qbo_round_trip_exact():
    out, checks = leaf._qbo_name_check("Customer")(
        [dict(r) for r in QBO_ROWS]
    )
    assert checks == 10
    assert out == QBO_EXPECTED
    wrapper_out = accounting._qbo_name_check("Customer")(
        [dict(r) for r in QBO_ROWS]
    )
    assert wrapper_out == (out, checks)


def test_patch_leaf_governs_wrapper(monkeypatch):
    def stub(rows, out=None):
        return (["stubbed"], 99)

    monkeypatch.setattr(leaf, "_xero_checks", stub)
    assert accounting._xero_checks([]) == (["stubbed"], 99)


def test_patch_leaf_factory_governs_wrapper_factory(monkeypatch):
    def stub_factory(column):
        def stub_checks(rows, out=None):
            return (["stubbed"], 7)

        return stub_checks

    monkeypatch.setattr(leaf, "_qbo_name_check", stub_factory)
    assert accounting._qbo_name_check("Customer")([]) == (["stubbed"], 7)


def test_patch_facade_does_not_rebind_leaf(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(accounting, "_xero_checks", sentinel)
    assert leaf._xero_checks is not sentinel
    out, checks = leaf._xero_checks([dict(r) for r in XERO_ROWS])
    assert (out, checks) == (XERO_EXPECTED, 11)
