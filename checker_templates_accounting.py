"""Accounting vendor templates for the free checker (track MV).

The Xero manual journal and QuickBooks Online customers and
vendors template definitions: their extra row checks and registry
entries. checker_templates re-exports every name here so existing
callers are unchanged. checker_templates_accounting is canonical
for patching these names.
"""

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _num,
    _parses,
    _violation,
)


def _xero_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    journals = []  # [first row, signed total]
    for i, row in enumerate(rows, 1):
        narration = row.get("Narration", "").strip()
        date = row.get("Date", "").strip()
        if narration or date or not journals:
            journals.append([i, 0.0])
            checks += 2
            if not narration:
                out.append(
                    _violation(
                        i,
                        "Narration",
                        "xero_journal_head",
                        "The first row of a journal needs a Narration",
                        "",
                    )
                )
            if not date:
                out.append(
                    _violation(
                        i,
                        "Date",
                        "xero_journal_head",
                        "The first row of a journal needs a Date",
                        "",
                    )
                )
            elif not any(
                _parses(date, fmt) for fmt in ("%b %d %Y", "%m/%d/%Y")
            ):
                out.append(
                    _violation(
                        i,
                        "Date",
                        "xero_date",
                        "Date must be mmm dd yyyy or mm/dd/yyyy",
                        date,
                    )
                )
        journals[-1][1] += _num(row.get("Amount", "").strip()) or 0.0
        for name_col, option_col in (
            ("TrackingName1", "TrackingOption1"),
            ("TrackingName2", "TrackingOption2"),
        ):
            if bool(row.get(name_col, "").strip()) != bool(
                row.get(option_col, "").strip()
            ):
                checks += 1
                out.append(
                    _violation(
                        i,
                        name_col,
                        "xero_tracking_pair",
                        f"{name_col} and {option_col} must be filled together",
                        row.get(name_col, ""),
                    )
                )
    for first, total in journals:
        checks += 1
        if abs(total) > 0.005:
            out.append(
                _violation(
                    first,
                    "Amount",
                    "xero_balance",
                    "Journal is unbalanced: signed Amount lines sum to "
                    f"{total:.2f}, debits positive and credits negative",
                    f"{total:.2f}",
                )
            )
    return out, checks


def _qbo_name_check(column):
    def checks(rows, out=None):
        out = [] if out is None else out
        for i, row in enumerate(rows, 1):
            name = row.get(column, "").strip()
            if ":" in name or '"' in name:
                out.append(
                    _violation(
                        i,
                        column,
                        "quickbooks_name_chars",
                        f"{column} names cannot contain a colon or quotation mark",
                        name,
                    )
                )
            if len(name) > 100:
                out.append(
                    _violation(
                        i,
                        column,
                        "quickbooks_name_length",
                        f"{column} names are limited to 100 characters",
                        name[:80],
                    )
                )
        return out, len(rows) * 2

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
