"""QuickBooks Online journal vendor template for the free checker
(track NU).

The QuickBooks Online journal template definition: its extra row
checks and registry entry, moved out of checker_templates_core.
checker_templates_core re-exports every name here so existing
callers are unchanged. checker_templates_journal is canonical for
patching the names that live here; patching them through
checker_templates_core, checker_templates, or checker is not
supported for leaf-internal calls. Pickle note: _journal_checks
pickles under this module path; old pickles naming
checker_templates_core resolve through its re-export.
"""

import datetime

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _num,
    _violation,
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


JOURNAL_TEMPLATES = {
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
