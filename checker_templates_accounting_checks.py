"""Accounting template row checks for the free checker (track SB).

The extra row checks for the accounting vendor templates: the
Xero manual journal checks and the QuickBooks Online name check
factory. They live here apart from the registry entries in
checker_templates_accounting, whose thin wrappers delegate to
this leaf through its module object, so patching a name here
governs the wrappers. checker_templates_accounting_checks is
canonical for the check bodies.
"""

from checker_templates_backoffice import (  # noqa: F401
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
