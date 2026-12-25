"""Accounting vendor templates for the free checker (track MV).

The Xero manual journal and QuickBooks Online customers and
vendors registry entries. Their extra row checks live in
checker_templates_accounting_checks (track SB); the thin wrappers
below delegate to that leaf through its module object, so the
check functions keep this module as their home and patching the
leaf governs the wrappers. Every name is re-exported here so
existing callers are unchanged.
"""

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _num,
    _parses,
    _violation,
)

import checker_templates_accounting_checks as _accounting_checks


def _xero_checks(rows, out=None):
    return _accounting_checks._xero_checks(rows, out)


def _qbo_name_check(column):
    leaf_checks = _accounting_checks._qbo_name_check(column)

    def checks(rows, out=None):
        return leaf_checks(rows, out)

    return checks


ACCOUNTING_TEMPLATES = {
    # https://central.xero.com/0/article/Add-import-and-post-manual-journals-US
    "xero-manual-journals": {
        "name": "Xero manual journal import",
        "vendor": "Xero",
        "summary": "Check a Xero manual journal CSV before you import it.",
        "description": (
            "Uses the template fields Xero documents: Narration, Date, "
            "Description, AccountCode, TaxRate, tracking name and option "
            "pairs, and Amount with debits positive and credits negative. "
            "The first row of each journal carries the narration and date; "
            "later lines leave them blank. Do not change the column "
            "headings, and each journal must balance before it can post."
        ),
        "source": "https://central.xero.com/0/article/Add-import-and-post-manual-journals-US",
        "must_have": {"Narration", "Date", "AccountCode", "Amount"},
        "checks": _xero_checks,
        "row_note": (
            300,
            "Xero imports up to 300 lines in one template file. "
            "Split this file before importing.",
        ),
        "columns": [
            _col("Narration"),
            _col("Date"),
            _col("Description"),
            _col("AccountCode", required=True),
            _col("TaxRate"),
            _col("TrackingName1"),
            _col("TrackingOption1"),
            _col("TrackingName2"),
            _col("TrackingOption2"),
            _col("Amount", "number", required=True),
        ],
    },
    # https://quickbooks.intuit.com/learn-support/en-us/help-article/migrate-services/move-lists-quickbooks-online/L6v7AmS9l_US_en_US
    # https://quickbooks.intuit.com/learn-support/en-us/help-article/customer-list/import-customers-vendors-email-contacts-quickbooks/L12erg8Db_US_en_US
    "quickbooks-customers": {
        "name": "QuickBooks Online customers import",
        "vendor": "QuickBooks Online",
        "summary": "Check a QuickBooks Online customer list CSV before you import it.",
        "description": (
            "Uses the customer columns Intuit recommends, left to right: "
            "Customer, Company, Email, Phone, Website, and billing address "
            "fields. Names must be unique across customers, vendors, and "
            "employees, with no colon or quotation mark. Re-importing a "
            "list creates duplicates instead of overwriting."
        ),
        "source": "https://quickbooks.intuit.com/learn-support/en-us/help-article/migrate-services/move-lists-quickbooks-online/L6v7AmS9l_US_en_US",
        "must_have": {"Customer"},
        "checks": _qbo_name_check("Customer"),
        "row_note": (
            1000,
            "QuickBooks Online list imports take up to 1000 rows per file. "
            "Split this file before importing.",
        ),
        "columns": [
            _col("Customer", required=True, unique=True),
            _col("Company"),
            _col("Email", "email"),
            *[
                _col(n)
                for n in (
                    "Phone",
                    "Website",
                    "Bill Street",
                    "Bill City",
                    "Bill State",
                    "Bill Zip",
                    "Bill Country",
                )
            ],
        ],
    },
    # https://quickbooks.intuit.com/learn-support/en-us/help-article/migrate-services/move-lists-quickbooks-online/L6v7AmS9l_US_en_US
    "quickbooks-vendors": {
        "name": "QuickBooks Online vendors import",
        "vendor": "QuickBooks Online",
        "summary": "Check a QuickBooks Online vendor list CSV before you import it.",
        "description": (
            "Uses the vendor columns Intuit recommends, left to right: "
            "Vendor, Company Name, Email, Phone, Website, and address "
            "fields. Names must be unique across customers, vendors, and "
            "employees, with no colon or quotation mark. Re-importing a "
            "list creates duplicates instead of overwriting."
        ),
        "source": "https://quickbooks.intuit.com/learn-support/en-us/help-article/migrate-services/move-lists-quickbooks-online/L6v7AmS9l_US_en_US",
        "must_have": {"Vendor"},
        "checks": _qbo_name_check("Vendor"),
        "row_note": (
            1000,
            "QuickBooks Online list imports take up to 1000 rows per file. "
            "Split this file before importing.",
        ),
        "columns": [
            _col("Vendor", required=True, unique=True),
            _col("Company Name"),
            _col("Email", "email"),
            *[
                _col(n)
                for n in (
                    "Phone",
                    "Website",
                    "Street",
                    "City",
                    "State",
                    "Zip",
                    "Country",
                )
            ],
        ],
    },
}
