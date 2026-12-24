"""Commerce, contacts, and journal vendor templates for the free
checker (track MZ).

The HubSpot contacts and QuickBooks Online journal template
definitions: their extra row checks and registry entries.
checker_templates re-exports every name here so existing callers
are unchanged. checker_templates_core is canonical for patching
the names that live here. The Shopify product definition lives in
checker_templates_shopify (track NS) and the WooCommerce product
definition lives in checker_templates_woo (track NH); both are
re-exported here, so the combined registry in checker_templates
keeps its established order, with the WooCommerce entry after the
CRM group.
"""

import datetime

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _num,
    _violation,
)

from checker_templates_woo import (  # noqa: F401  (re-exported)
    WOOCOMMERCE_TEMPLATES,
    _WOO_TYPES,
    _woocommerce_checks,
)


from checker_templates_shopify import (  # noqa: F401  (re-exported)
    SHOPIFY_TEMPLATES,
    TF,
    _shopify_checks,
)


def _journal_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    totals = {}  # Journal No. -> [first row, debits, credits]
    for i, row in enumerate(rows, 1):
        date = row.get("Journal Date", "").strip()
        if date:
            checks += 1
            ok = False
            for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
                try:
                    datetime.datetime.strptime(date, fmt)
                    ok = True
                except ValueError:
                    pass
            if not ok:
                out.append(
                    _violation(
                        i,
                        "Journal Date",
                        "journal_date",
                        "Journal Date must be yyyy-mm-dd or mm/dd/yyyy",
                        date,
                    )
                )

        debit, credit = row.get("Debits", "").strip(), row.get("Credits", "").strip()
        filled = [v for v in (debit, credit) if v]
        checks += 1
        if len(filled) != 1 or not ((_num(filled[0]) or 0) > 0):
            out.append(
                _violation(
                    i,
                    "Debits",
                    "journal_line",
                    "Each line needs exactly one of Debits or Credits, greater than 0",
                    f"{debit} / {credit}",
                )
            )

        account = row.get("Account Name", "").casefold()
        if "accounts payable" in account or "accounts receivable" in account:
            checks += 1
            if not row.get("Name", "").strip():
                out.append(
                    _violation(
                        i,
                        "Name",
                        "journal_name",
                        "Name is required on Accounts Payable and "
                        "Accounts Receivable lines",
                        "",
                    )
                )

        number = row.get("Journal No.", "").strip()
        if number:
            entry = totals.setdefault(number, [i, 0.0, 0.0])
            entry[1] += _num(debit) or 0.0
            entry[2] += _num(credit) or 0.0

    for number, (first, debits, credits) in totals.items():
        checks += 1
        if abs(debits - credits) > 0.005:
            out.append(
                _violation(
                    first,
                    "Journal No.",
                    "journal_balance",
                    f"Journal {number} is unbalanced: debits {debits:.2f}, "
                    f"credits {credits:.2f}",
                    number,
                )
            )
    return out, checks


CORE_TEMPLATES = {
    **SHOPIFY_TEMPLATES,
    # https://knowledge.hubspot.com/properties/hubspots-default-contact-properties
    # https://knowledge.hubspot.com/import-and-export/understand-the-import-tool
    # https://knowledge.hubspot.com/records/use-lifecycle-stages
    "hubspot-contacts": {
        "name": "HubSpot contacts import",
        "vendor": "HubSpot",
        "summary": "Check a HubSpot contacts CSV before you import it.",
        "description": (
            "Email is HubSpot's unique identifier for contacts, so every row "
            "needs a valid, non-duplicate email. Lifecycle stage and Lead "
            "status must use HubSpot's default values. Other default contact "
            "properties are accepted as text."
        ),
        "source": "https://knowledge.hubspot.com/import-and-export/understand-the-import-tool",
        "must_have": {"Email"},
        "checks": None,
        "columns": [
            _col("Email", "email", required=True, unique=True),
            *[
                _col(n)
                for n in (
                    "First name",
                    "Last name",
                    "Phone number",
                    "Company name",
                    "Job title",
                    "Website URL",
                    "City",
                    "State/Region",
                    "Country/Region",
                    "Postal code",
                    "Contact owner",
                )
            ],
            _col(
                "Lifecycle stage",
                allowed=[
                    "Subscriber",
                    "Lead",
                    "Marketing Qualified Lead",
                    "Sales Qualified Lead",
                    "Opportunity",
                    "Customer",
                    "Evangelist",
                    "Other",
                ],
            ),
            _col(
                "Lead status",
                allowed=[
                    "New",
                    "Open",
                    "In Progress",
                    "Open Deal",
                    "Unqualified",
                    "Attempted to Contact",
                    "Connected",
                    "Bad Timing",
                ],
            ),
        ],
    },
    # https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/import-journal-entries-quickbooks-online/L4tQBwbs7_US_en_US
    "quickbooks-journal": {
        "name": "QuickBooks Online journal import",
        "vendor": "QuickBooks Online",
        "summary": "Check a QuickBooks Online journal entry CSV before you import it.",
        "description": (
            "Checks the six journal import fields Intuit documents plus Name. "
            "Every line needs a journal number, a date (yyyy-mm-dd or "
            "mm/dd/yyyy), an account, and exactly one positive debit or "
            "credit. Each journal entry must balance, and lines posted to "
            "Accounts Payable or Accounts Receivable need a Name."
        ),
        "source": "https://quickbooks.intuit.com/learn-support/en-us/help-article/import-export-data-files/import-journal-entries-quickbooks-online/L4tQBwbs7_US_en_US",
        "must_have": {"Journal No.", "Journal Date", "Account Name"},
        "checks": _journal_checks,
        "row_note": (
            1000,
            "QuickBooks Online imports up to 1000 lines per file. "
            "Split this file before importing.",
        ),
        "columns": [
            _col("Journal No.", required=True),
            _col("Journal Date", required=True),
            _col("Account Name", required=True),
            _col("Journal/Description"),
            _col("Debits", "number", min=0),
            _col("Credits", "number", min=0),
            _col("Name"),
        ],
    },
}
