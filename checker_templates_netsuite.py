"""NetSuite template for the free checker (track NQ).

The NetSuite journal entry template definition: its extra row
checks and registry entry. Extracted from
checker_templates_backoffice, which re-exports every name here
so existing callers are unchanged. checker_templates_netsuite
is canonical for patching these names. The shared template
helpers (_violation, _col, _num) are imported from
checker_templates_items, their canonical home, so this leaf
never imports checker_templates_backoffice and the two modules
cannot form an import cycle. The moved function pickles under
this module path; old pickles resolve through the backoffice
re-export.
"""

from checker_templates_items import _col, _num, _violation


def _netsuite_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    entries = {}
    for i, row in enumerate(rows, 1):
        key = (
            row.get("External ID", "").strip()
            or row.get("Entry No.", "").strip()
            or "single-entry"
        )
        entry = entries.setdefault(key, [i, 0, 0.0, 0.0])
        entry[1] += 1
        debit = row.get("Debit", "").strip()
        credit = row.get("Credit", "").strip()
        debit = "" if debit == "-" else debit
        credit = "" if credit == "-" else credit
        filled = [v for v in (debit, credit) if v]
        checks += 1
        if len(filled) != 1 or not ((_num(filled[0]) or 0) > 0):
            out.append(
                _violation(
                    i,
                    "Debit",
                    "netsuite_line",
                    "Each line needs exactly one of Debit or Credit, greater than 0",
                    f"{debit} / {credit}",
                )
            )
        entry[2] += _num(debit) or 0.0
        entry[3] += _num(credit) or 0.0
    for first, lines, debits, credits in entries.values():
        checks += 2
        if lines < 2:
            out.append(
                _violation(
                    first,
                    "Account",
                    "netsuite_entry_lines",
                    "A journal entry needs at least 2 lines",
                    str(lines),
                )
            )
        if abs(debits - credits) > 0.005:
            out.append(
                _violation(
                    first,
                    "Debit",
                    "netsuite_balance",
                    f"Journal entry is unbalanced: debits {debits:.2f}, "
                    f"credits {credits:.2f}",
                    f"{debits:.2f} / {credits:.2f}",
                )
            )
    return out, checks


NETSUITE_TEMPLATES = {
    # https://docs.oracle.com/en/cloud/saas/netsuite/ns-online-help/section_N433632.html
    # https://docs.oracle.com/en/cloud/saas/netsuite/ns-online-help/section_1534492479.html
    # https://docs.oracle.com/en/cloud/saas/netsuite/ns-online-help/section_1534492737.html
    "netsuite-journal": {
        "name": "NetSuite journal entry import",
        "vendor": "NetSuite",
        "summary": "Check a NetSuite journal entry CSV before you import it.",
        "description": (
            "Checks the standard header and line fields Oracle documents "
            "for journal entry CSV import. Account is required and must "
            "match an existing account exactly, each entry needs at least "
            "two lines, and debits must equal credits. Template columns "
            "vary by form, so columns beyond these documented fields are "
            "listed as unchecked."
        ),
        "source": "https://docs.oracle.com/en/cloud/saas/netsuite/ns-online-help/section_N433632.html",
        "must_have": {"Account"},
        "checks": _netsuite_checks,
        "columns": [
            *[
                _col(n)
                for n in (
                    "External ID",
                    "Entry No.",
                    "Date",
                    "Memo",
                    "Subsidiary",
                    "Currency",
                    "Posting Period",
                    "Department",
                    "Class",
                )
            ],
            _col("Exchange Rate", "number"),
            _col("Account", required=True),
            _col("Debit", "number", min=0),
            _col("Credit", "number", min=0),
            _col("Name"),
            _col("Location"),
        ],
    },
}
