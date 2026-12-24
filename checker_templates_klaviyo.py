"""Klaviyo template for the free checker (track NO).

The Klaviyo list import template definition: its extra row checks
and registry entry. Extracted from checker_templates_backoffice,
which re-exports every name here so existing callers are
unchanged. checker_templates_klaviyo is canonical for patching
these names. The shared template helpers (_violation, _col) are
imported from checker_templates_items, their canonical home, so
this leaf never imports checker_templates_backoffice and the two
modules cannot form an import cycle. The moved function pickles
under this module path; old pickles resolve through the
backoffice re-export.
"""

import datetime

from checker_templates_items import _col, _violation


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



KLAVIYO_TEMPLATES = {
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
}
