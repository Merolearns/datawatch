"""Back-office vendor templates for the free checker (track MT).

The NetSuite and Klaviyo template definitions: their extra row
checks and registry entries. The Square and Gusto definitions and
the shared template helpers (_violation, _col, _num, _parses)
live in checker_templates_items and are re-exported here, and
BACKOFFICE_TEMPLATES merges their registry entries, so existing
callers are unchanged. checker_templates_backoffice is canonical
for patching the NetSuite and Klaviyo names;
checker_templates_items is canonical for the helpers and the
Square and Gusto names.
"""

import datetime

from checker_templates_items import (  # noqa: F401  (re-exported)
    ITEMS_TEMPLATES,
    _col,
    _gusto_checks,
    _num,
    _parses,
    _square_checks,
    _violation,
)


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


_KLAVIYO_CONSENT = {
    "subscribed",
    "unsubscribed",
    "never subscribed",
    "subscribe",
    "unsubscribe",
    "never subscribe",
}


def _klaviyo_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    id_cols = ("Email", "Email Address", "Phone Number", "External ID")
    present = [c for c in id_cols if rows and c in rows[0]]
    checks += 1
    if not present:
        out.append(
            _violation(
                1,
                "Email",
                "klaviyo_identifier",
                "Add an identifier column: Email, Email Address, "
                "Phone Number, or External ID",
                "",
            )
        )
    seen = {}
    for i, row in enumerate(rows, 1):
        email = (
            row.get("Email", "").strip() or row.get("Email Address", "").strip()
        )
        phone = row.get("Phone Number", "").strip()
        checks += 1
        if present and not any(row.get(c, "").strip() for c in present):
            out.append(
                _violation(
                    i,
                    present[0],
                    "klaviyo_identifier",
                    "Every row needs an email, phone number, or External ID",
                    "",
                )
            )
        for label, value in (("Email", email.casefold()), ("Phone Number", phone)):
            if value:
                checks += 1
                if (label, value) in seen:
                    out.append(
                        _violation(
                            i,
                            label,
                            "klaviyo_duplicate",
                            f"Duplicate {label} in this file; Klaviyo skips "
                            "duplicate identifiers",
                            value,
                        )
                    )
                seen[(label, value)] = i
        for col, needs, needed in (
            ("Email Marketing Consent", email, "an email address"),
            ("SMS Marketing Consent", phone, "a phone number"),
            ("SMS Transactional Consent", phone, "a phone number"),
        ):
            value = row.get(col, "").strip()
            if value:
                checks += 1
                if value.casefold() not in _KLAVIYO_CONSENT:
                    out.append(
                        _violation(
                            i,
                            col,
                            "klaviyo_consent",
                            f"{col} must be Subscribed, Unsubscribed, or "
                            "Never subscribed",
                            value,
                        )
                    )
                if not needs:
                    out.append(
                        _violation(
                            i,
                            col,
                            "klaviyo_consent_identifier",
                            f"{col} needs {needed} on the same row",
                            value,
                        )
                    )
        stamp = row.get("Email Marketing Consent Timestamp", "").strip()
        if stamp:
            checks += 1
            parsed = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    parsed = datetime.datetime.strptime(stamp, fmt)
                    break
                except ValueError:
                    pass
            if parsed is None or parsed.year < 1990:
                out.append(
                    _violation(
                        i,
                        "Email Marketing Consent Timestamp",
                        "klaviyo_consent_timestamp",
                        "Consent timestamp must be a valid date on or after "
                        "1990-01-01",
                        stamp,
                    )
                )
    return out, checks


BACKOFFICE_TEMPLATES = {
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
    # https://help.klaviyo.com/hc/en-us/articles/115005251128
    # https://help.klaviyo.com/hc/en-us/articles/115005078807
    "klaviyo-list": {
        "name": "Klaviyo list import",
        "vendor": "Klaviyo",
        "summary": "Check a Klaviyo list CSV before you import it.",
        "description": (
            "Every row needs a unique identifier: email, phone number, or "
            "External ID, with no duplicates in the file. Consent columns "
            "accept Subscribed, Unsubscribed, or Never subscribed, and a "
            "blank consent cell leaves existing consent unchanged. Klaviyo "
            "imports CSV only, and a semicolon-delimited file imports as a "
            "single field."
        ),
        "source": "https://help.klaviyo.com/hc/en-us/articles/115005251128",
        "must_have": set(),
        "checks": _klaviyo_checks,
        "columns": [
            _col("Email", "email"),
            _col("Email Address", "email"),
            *[
                _col(n)
                for n in (
                    "Phone Number",
                    "External ID",
                    "First Name",
                    "Last Name",
                    "Email Marketing Consent",
                    "SMS Marketing Consent",
                    "SMS Transactional Consent",
                    "Email Marketing Consent Timestamp",
                )
            ],
        ],
    },
    **ITEMS_TEMPLATES,
}
