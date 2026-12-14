"""Public front door: landing page, free anonymous checker, template pages.

Uploaded rows are never stored: the file is parsed and validated in memory,
and the downloads are built in the browser from the result page. Only when a
visitor chooses "save as recurring contract" is the contract (column names
and rules, no rows) stored, briefly, until they sign in or sign up.
"""

import collections
import csv
import datetime
import io
import json
import math
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import escape

import changelog
import engine
import examples as _examples
import store

bp = Blueprint("checker", __name__)

MAX_ROWS = 2000
MAX_COLUMNS = 100
# Raw rows read, blank ones included, so a file of empty lines or an XLSX
# with a huge declared range cannot keep the parser busy.
MAX_SCANNED_ROWS = 10_000
# Cells in one raw row, checked before any per-cell conversion.
MAX_RAW_WIDTH = 1000
# Total characters kept across header and data cells. Matches the 5 MB upload
# cap, so any CSV that fits the upload fits here; it stops an XLSX whose
# shared strings repeat one long value from inflating the result page.
MAX_TEXT_CHARS = 5_000_000
XLSX_MAX_UNCOMPRESSED = engine.XLSX_MAX_UNCOMPRESSED
XLSX_MAX_ENTRIES = engine.XLSX_MAX_ENTRIES
PENDING_TTL = 30 * 60  # seconds an anonymous saved contract waits for sign-up
PENDING_MAX_LIVE = 1000
SAVE_FIELD_MAX = 200_000  # characters in the posted contract JSON
TYPES = ("string", "integer", "number", "boolean", "date", "email")
DELIMITERS = engine.DELIMITERS


class CheckError(ValueError):
    pass


def _col(
    name,
    col_type="string",
    required=False,
    unique=False,
    min=None,
    pattern=None,
    allowed=None,
):
    return {
        "name": name,
        "type": col_type,
        "required": required,
        "unique": unique,
        "min": min,
        "max": None,
        "pattern": pattern,
        "allowed": allowed,
    }


TF = ["true", "false"]


def _shopify_checks(rows, out=None):
    """A row with a blank Title is a variant/image row and must carry the
    product's URL handle."""
    out = [] if out is None else out
    for i, row in enumerate(rows, 1):
        if not row.get("Title", "").strip() and not row.get("URL handle", "").strip():
            out.append(
                _violation(
                    i,
                    "Title",
                    "shopify_title",
                    "Title is blank, so URL handle is needed to "
                    "attach this variant or image row to a product",
                    "",
                )
            )
    return out, len(rows)


def _num(value):
    try:
        return float(value)
    except ValueError:
        return None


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



def _full_name_check(full, first, last, rule):
    def checks(rows, out=None):
        out = [] if out is None else out
        for i, row in enumerate(rows, 1):
            if row.get(full, "").strip() and (
                row.get(first, "").strip() or row.get(last, "").strip()
            ):
                out.append(
                    _violation(
                        i,
                        full,
                        rule,
                        f"Use {full} or {first} and {last}, not both",
                        row.get(full, ""),
                    )
                )
        return out, len(rows)

    return checks


def _mailchimp_checks(rows, out=None):
    out = [] if out is None else out
    for i, row in enumerate(rows, 1):
        email = row.get("Email Address", "").strip().casefold()
        local = email.split("@", 1)[0]
        if local in ("postmaster", "noreply", "no-reply", "abuse"):
            out.append(
                _violation(
                    i,
                    "Email Address",
                    "mailchimp_role_address",
                    "Mailchimp removes role-based addresses from imports",
                    row.get("Email Address", ""),
                )
            )
        for col in ("First Name", "Last Name"):
            value = row.get(col, "")
            if len(value.encode("utf-8")) > 255:
                out.append(
                    _violation(
                        i,
                        col,
                        "mailchimp_text_length",
                        f"{col} is over 255 bytes and Mailchimp clips it",
                        value[:80],
                    )
                )
    return out, len(rows) * 3


_WOO_TYPES = {
    "simple",
    "variable",
    "grouped",
    "external",
    "variation",
    "virtual",
    "downloadable",
}


def _woocommerce_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    for i, row in enumerate(rows, 1):
        raw_type = row.get("Type", "").strip()
        if raw_type:
            checks += 1
            tokens = [t.strip() for t in raw_type.split(",") if t.strip()]
            bad = [t for t in tokens if t not in _WOO_TYPES]
            if bad:
                out.append(
                    _violation(
                        i,
                        "Type",
                        "woocommerce_type",
                        "Type must use WooCommerce product types: "
                        + ", ".join(sorted(_WOO_TYPES)),
                        raw_type,
                    )
                )
            if "variation" in tokens:
                checks += 1
                if not row.get("Parent", "").strip():
                    out.append(
                        _violation(
                            i,
                            "Parent",
                            "woocommerce_variation",
                            "Variation rows need a Parent SKU or id",
                            row.get("Parent", ""),
                        )
                    )
        stock = row.get("Stock", "").strip()
        if stock:
            checks += 1
            if stock != "parent" and _num(stock) is None:
                out.append(
                    _violation(
                        i,
                        "Stock",
                        "woocommerce_stock",
                        "Stock must be a number, parent, or blank",
                        stock,
                    )
                )
    return out, checks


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


def _parses(value, fmt):
    try:
        datetime.datetime.strptime(value, fmt)
        return True
    except ValueError:
        return False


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


def _square_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    items = {}
    for i, row in enumerate(rows, 1):
        price = row.get("Price", "").strip()
        if price:
            checks += 1
            if price != "Variable" and (
                _num(price) is None or _num(price) < 0
            ):
                out.append(
                    _violation(
                        i,
                        "Price",
                        "square_price",
                        "Price must be blank, Variable, or a number of 0 or more",
                        price,
                    )
                )
        name = row.get("Item Name", "").strip()
        if name:
            checks += 1
            category = (
                row.get("Category", "").strip() or row.get("Categories", "").strip()
            )
            signature = (category, row.get("Description", "").strip())
            if name in items and items[name] != signature:
                out.append(
                    _violation(
                        i,
                        "Item Name",
                        "square_variation_match",
                        "An item and its variations must share the same "
                        "category and description",
                        name,
                    )
                )
            items.setdefault(name, signature)
    return out, checks


def _gusto_checks(rows, out=None):
    out = [] if out is None else out
    seen = {}
    for i, row in enumerate(rows, 1):
        date = row.get("Start date", "").strip()
        if date and not any(
            _parses(date, fmt) for fmt in ("%m/%d/%Y", "%Y/%m/%d")
        ):
            out.append(
                _violation(
                    i,
                    "Start date",
                    "gusto_start_date",
                    "Start date must be MM/DD/YYYY or YYYY/MM/DD",
                    date,
                )
            )
        email = row.get("Email", "").strip().casefold()
        if email:
            if email in seen:
                out.append(
                    _violation(
                        i,
                        "Email",
                        "gusto_duplicate_email",
                        "Duplicate email in this file",
                        email,
                    )
                )
            seen[email] = i
    return out, len(rows) * 2


TEMPLATES = {
    # https://help.shopify.com/en/manual/products/import-export/using-csv#csv-file-description
    "shopify-products": {
        "name": "Shopify product import",
        "vendor": "Shopify",
        "summary": "Check a Shopify product CSV before you import it.",
        "description": (
            "Validates the columns Shopify documents for product imports: URL "
            "handles with only letters, numbers, and dashes, prices and costs "
            "of 0 or more, whole-number inventory and weights, and the fixed "
            "values Shopify accepts for status, tax, inventory tracker, "
            "weight unit, and true/false fields. Rows with a blank Title are "
            "treated as variant or image rows and must carry a URL handle."
        ),
        "source": "https://help.shopify.com/en/manual/products/import-export/using-csv#csv-file-description",
        "must_have": {"Title"},
        "checks": _shopify_checks,
        "columns": [
            _col("Title"),
            _col("URL handle", pattern="[A-Za-z0-9-]+"),
            *[
                _col(n)
                for n in (
                    "Description",
                    "Vendor",
                    "Product category",
                    "Type",
                    "Tags",
                    "Collection",
                )
            ],
            _col("Published on online store", allowed=TF),
            # Shopify: when the Status column is present it needs a value.
            # Columns absent from the file are left out of the contract.
            _col("Status", required=True, allowed=["active", "draft", "archived"]),
            *[_col(f"Option{i} {k}") for i in (1, 2, 3) for k in ("name", "value")],
            _col("SKU"),
            _col("Barcodes"),
            *[
                _col(n, "number", min=0)
                for n in ("Price", "Compare-at price", "Cost per item")
            ],
            _col("Charge tax", allowed=TF),
            _col(
                "Inventory tracker",
                allowed=["shopify", "shipwire", "amazon_marketplace_web"],
            ),
            _col("Inventory quantity", "integer"),
            _col("Continue selling when out of stock", allowed=["deny", "continue"]),
            _col("Weight value (grams)", "integer", min=0),
            _col("Weight unit for display", allowed=["g", "kg", "lb", "oz"]),
            _col("Requires shipping", allowed=TF),
            _col("Fulfillment service"),
            *[
                _col(n)
                for n in (
                    "Product image URL",
                    "Variant image URL",
                    "Image alt text",
                    "SEO title",
                    "SEO description",
                )
            ],
            _col("Image position", "integer", min=1),
            _col("Gift card", allowed=TF),
        ],
    },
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
    # https://help.salesforce.com/s/articleView?id=sf.field_mapping_for_other_data_sources_and_organization_import.htm&language=en_US&type=5
    # https://help.salesforce.com/s/articleView?id=sf.import_limits.htm&language=en_US&type=5
    "salesforce-contacts": {
        "name": "Salesforce contacts import",
        "vendor": "Salesforce",
        "summary": "Check a Salesforce contacts CSV before you import it.",
        "description": (
            "Uses the import-file labels Salesforce documents for the Data "
            "Import Wizard: Last Name is required, the email header is "
            "E-mail Address, and Email Opt Out is 1 or 0. Use Contact Full "
            "Name or First Name and Last Name, not both. The wizard imports "
            "up to 50,000 records at a time. Salesforce does not enforce "
            "unique contact emails, so check duplicates against your "
            "matching choice before importing."
        ),
        "source": "https://help.salesforce.com/s/articleView?id=sf.field_mapping_for_other_data_sources_and_organization_import.htm&language=en_US&type=5",
        "must_have": {"Last Name"},
        "checks": _full_name_check(
            "Contact Full Name", "First Name", "Last Name", "salesforce_full_name"
        ),
        "columns": [
            _col("Account Name"),
            _col("First Name"),
            _col("Last Name", required=True),
            _col("Contact Full Name"),
            _col("E-mail Address", "email"),
            _col("Email Opt Out", allowed=["1", "0"]),
            *[
                _col(n)
                for n in (
                    "Salutation",
                    "Title",
                    "Department",
                    "Lead Source",
                    "Business Phone",
                    "Mobile Phone",
                    "Home Phone",
                    "Mailing Street 1",
                    "Mailing Street 2",
                    "Mailing Street 3",
                    "Mailing City",
                    "Mailing State",
                    "Mailing Postal Code",
                    "Mailing Country",
                    "Website",
                    "Industry",
                    "Rating",
                    "Account Type",
                    "Account Phone",
                    "Account Number",
                    "SIC Code",
                    "Ticker Symbol",
                    "Birthdate",
                    "Contact Description",
                    "Account Description",
                )
            ],
            _col("Employees", "integer", min=0),
            _col("Revenue", "number"),
        ],
    },
    # https://help.salesforce.com/s/articleView?id=xcloud.field_mapping_for_importing_leads.htm&language=en_US&type=5
    "salesforce-leads": {
        "name": "Salesforce leads import",
        "vendor": "Salesforce",
        "summary": "Check a Salesforce leads CSV before you import it.",
        "description": (
            "Company, Last Name, and Lead Status are the required lead "
            "fields. A bare Status column is campaign history status in "
            "Salesforce mapping, not Lead Status, so name the column Lead "
            "Status. Use Full Name or First Name and Last Name, not both, "
            "and Email Opt Out is 1 or 0."
        ),
        "source": "https://help.salesforce.com/s/articleView?id=xcloud.field_mapping_for_importing_leads.htm&language=en_US&type=5",
        "must_have": {"Company", "Last Name", "Lead Status"},
        "checks": _full_name_check(
            "Full Name", "First Name", "Last Name", "salesforce_full_name"
        ),
        "columns": [
            _col("Company", required=True),
            _col("First Name"),
            _col("Last Name", required=True),
            _col("Full Name"),
            _col("Email", "email"),
            _col("Email Opt Out", allowed=["1", "0"]),
            _col("Lead Status", required=True),
            *[
                _col(n)
                for n in (
                    "Lead Source",
                    "Industry",
                    "Rating",
                    "Salutation",
                    "Title",
                    "Phone",
                    "Mobile Phone",
                    "Fax",
                    "Website",
                    "Street 1",
                    "Street 2",
                    "Street 3",
                    "City",
                    "State",
                    "Postal Code",
                    "Country",
                    "Description",
                    "Status",
                )
            ],
            _col("Annual Revenue", "number", min=0),
            _col("No. of Employees", "integer", min=0),
        ],
    },
    # https://mailchimp.com/help/import-contacts-mailchimp/
    # https://mailchimp.com/help/format-guidelines-for-your-import-file/
    "mailchimp-audience": {
        "name": "Mailchimp audience import",
        "vendor": "Mailchimp",
        "summary": "Check a Mailchimp audience CSV before you import it.",
        "description": (
            "Email Address is required, one email per contact, and duplicate "
            "addresses are excluded or update the existing profile. Columns "
            "may be in any order and unmatched columns are not imported. "
            "Email marketing status is chosen in the import screens, not in "
            "the CSV, and a semicolon-delimited file fails the import."
        ),
        "source": "https://mailchimp.com/help/import-contacts-mailchimp/",
        "must_have": {"Email Address"},
        "checks": _mailchimp_checks,
        "columns": [
            _col("Email Address", "email", required=True, unique=True),
            *[
                _col(n)
                for n in (
                    "First Name",
                    "Last Name",
                    "Address",
                    "Phone",
                    "SMS phone number",
                    "Birthday",
                    "Tags",
                    "Website",
                    "Marketing Permissions",
                )
            ],
        ],
    },
    # https://woocommerce.com/document/product-csv-importer-exporter/
    # https://github.com/woocommerce/woocommerce/blob/trunk/plugins/woocommerce/sample-data/sample_products.csv
    "woocommerce-products": {
        "name": "WooCommerce product import",
        "vendor": "WooCommerce",
        "summary": "Check a WooCommerce product CSV before you import it.",
        "description": (
            "Name is the one column WooCommerce marks required. Type, "
            "visibility, tax status, and published values must use the "
            "documented fixed values, prices are numbers without currency "
            "symbols, and variation rows need a Parent. "
            "Dimension headers carry your store unit; the official sample "
            "uses Weight (lbs) and Length (in), so rename those headers to "
            "match your store before importing."
        ),
        "source": "https://woocommerce.com/document/product-csv-importer-exporter/",
        "must_have": {"Name"},
        "checks": _woocommerce_checks,
        "columns": [
            _col("ID", "integer"),
            _col("Type"),
            _col("SKU", unique=True),
            _col("Name", required=True),
            _col("Published", allowed=["1", "0", "-1", "2", "true", "false"]),
            _col("Is featured?", allowed=["1", "0"]),
            _col(
                "Visibility in catalog",
                allowed=["visible", "catalog", "search", "hidden"],
            ),
            _col("Short description"),
            _col("Description"),
            _col("Date sale price starts", "date"),
            _col("Date sale price ends", "date"),
            _col("Tax status", allowed=["taxable", "shipping", "none"]),
            _col("Tax class"),
            _col("In stock?", allowed=["1", "0"]),
            _col("Stock"),
            _col("Backorders allowed?", allowed=["1", "0", "notify"]),
            _col("Sold individually?", allowed=["1", "0"]),
            *[
                _col(n, "number", min=0)
                for n in (
                    "Weight (lbs)",
                    "Length (in)",
                    "Width (in)",
                    "Height (in)",
                    "Sale price",
                    "Regular price",
                )
            ],
            _col("Allow customer reviews?", allowed=["1", "0"]),
            *[
                _col(n)
                for n in (
                    "Purchase note",
                    "Categories",
                    "Tags",
                    "Shipping class",
                    "Images",
                    "Download limit",
                    "Download expiry days",
                    "Parent",
                    "Grouped products",
                    "Upsells",
                    "Cross-sells",
                    "External URL",
                    "Button text",
                )
            ],
            _col("Position", "integer"),
            _col("Attribute 1 name"),
            _col("Attribute 1 value(s)"),
            _col("Attribute 1 visible", allowed=["1", "0"]),
            _col("Attribute 1 global", allowed=["1", "0"]),
            _col("Attribute 2 name"),
            _col("Attribute 2 value(s)"),
            _col("Attribute 2 visible", allowed=["1", "0"]),
            _col("Attribute 2 global", allowed=["1", "0"]),
            _col("Download 1 name"),
            _col("Download 1 URL"),
            _col("Download 2 name"),
            _col("Download 2 URL"),
        ],
    },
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
    # https://squareup.com/help/us/en/article/5153-import-items-online
    # https://squareup.com/help/article/6172-import-item-library-troubleshooting
    "square-items": {
        "name": "Square item library import",
        "vendor": "Square",
        "summary": "Check a Square item library CSV before you import it.",
        "description": (
            "Checks the columns Square documents as required, Item Name, "
            "Variation Name, Description, SKU, and Token, plus documented "
            "values for Item Type, GTIN, and Price. The Square template is "
            "account-specific: do not rename the downloaded file or reorder "
            "or delete its columns. Extra template columns pass through "
            "unchecked and are listed after the check."
        ),
        "source": "https://squareup.com/help/us/en/article/5153-import-items-online",
        "must_have": {"Item Name", "Variation Name", "Description", "SKU", "Token"},
        "checks": _square_checks,
        "columns": [
            _col("Token"),
            _col("Item Name", required=True),
            _col("Variation Name"),
            _col("Description"),
            _col("SKU"),
            _col("Category"),
            _col("Categories"),
            _col("Reporting Category"),
            _col("Price"),
            _col(
                "Item Type",
                allowed=[
                    "Standard",
                    "Prepared food and beverage",
                    "Physical good",
                    "Event",
                    "Digital",
                    "Other",
                    "Bundle",
                    "Service",
                    "Donation",
                ],
            ),
            _col("GTIN", pattern="[0-9]{8}|[0-9]{12,14}"),
            _col("Modifier Set"),
            _col("New Quantity", "integer", min=0),
        ],
    },
    # https://support.gusto.com/team-management/hr-tools/offer-letters/1001604681/Hire-new-employees.htm
    "gusto-team-members": {
        "name": "Gusto team member import",
        "vendor": "Gusto",
        "summary": "Check a Gusto team member CSV before you import it.",
        "description": (
            "Your file is checked in memory and its rows are not stored. "
            "Uses the bulk-add columns Gusto documents for US employees, "
            "contractors, and unpaid team members: member type, legal "
            "name, start date as MM/DD/YYYY or YYYY/MM/DD, and optional "
            "email and job title. Compensation, tax, and SSN details are "
            "entered in Gusto after upload, not in this CSV."
        ),
        "source": "https://support.gusto.com/team-management/hr-tools/offer-letters/1001604681/Hire-new-employees.htm",
        "must_have": {"Member type", "Legal first name", "Last name", "Start date"},
        "checks": _gusto_checks,
        "columns": [
            _col(
                "Member type",
                allowed=[
                    "Employee",
                    "Contractor (individual)",
                    "Contractor (business)",
                    "Unpaid team member",
                ],
            ),
            _col("Legal first name", required=True),
            _col("Last name", required=True),
            _col("Middle initial"),
            _col("Preferred first name"),
            _col("Email", "email"),
            _col("Start date", required=True),
            _col("Job title"),
        ],
    },
}
TEMPLATE_VARIANTS = ("full", "required")

# Example contracts (examples.py): fictional recurring files with no
# vendor standard. They share the template shape so the checker,
# save flow, and builder serve both, but they are not vendor
# templates and never take part in template suggestion.
EXAMPLES = _examples.EXAMPLES


def template_required_columns(slug):
    """Copies of the columns the vendor requires, in template order.

    A column counts as required when the template marks it must-have
    (the column has to be present in the file) or required on every
    row. Returns None for an unknown slug and an empty list when the
    vendor requires no single column (Klaviyo accepts any one
    identifier column, so there is no honest required-only set).
    """
    tpl = TEMPLATES.get(slug)
    if tpl is None:
        return None
    must_have = tpl.get("must_have") or set()
    return [
        dict(column)
        for column in tpl["columns"]
        if column["name"] in must_have or column.get("required")
    ]


def template_contract(slug, variant="full"):
    """A fresh copy of a template's column contract, or None.

    This is the column-rule contract only. A template's cross-row checks
    (journal balance, variant rows, and similar vendor rules) run in the
    free checker and are not part of a saved recurring contract.

    variant="full" keeps every documented column. variant="required"
    keeps only the columns the vendor requires (see
    template_required_columns), so a first run does not flood
    missing-column errors for optional columns the delivery never
    includes; optional columns can be added later by editing. The
    required variant returns None when the vendor requires no single
    column, so callers never save an empty contract.
    """
    tpl = TEMPLATES.get(slug)
    if tpl is None:
        return None
    if variant == "required":
        columns = template_required_columns(slug)
        if not columns:
            return None
    elif variant == "full":
        columns = [dict(column) for column in tpl["columns"]]
    else:
        return None
    return {
        "name": tpl["name"],
        "columns": columns,
    }


def example_contract(slug):
    """A fresh copy of an example's full column contract, or None."""
    ex = EXAMPLES.get(slug)
    if ex is None:
        return None
    # The saved dataset keeps the example label so nobody later
    # mistakes the invented rules for an agreed standard.
    contract = {
        "name": ex["name"] + " (example)",
        "columns": [dict(c) for c in ex["columns"]],
    }
    if ex.get("cross_rules"):
        contract["cross_rules"] = [dict(r) for r in ex["cross_rules"]]
    return contract


def _entry(slug):
    """The template or example behind a checker slug, or None."""
    return TEMPLATES.get(slug) or EXAMPLES.get(slug)


# Klaviyo has no single must-have column: any one identifier column will
# do, matching the template's own import rule.
_SUGGESTION_IDENTIFIERS = {
    "klaviyo-list": {"email", "email address", "phone number", "external id"},
}
_SUGGESTION_MIN_MATCHED = 4
_SUGGESTION_MIN_FILE_COVERAGE = 0.6


def suggest_template(header):
    """Suggest a vendor template from file headers, or return None.

    Conservative, headers only, exact case-insensitive name matches (the
    same matching the template check itself uses). A template is
    suggested only when all of these hold:

    - every must-have column is present (Klaviyo: at least one
      identifier column instead),
    - at least 4 headers match the template,
    - at least 60% of the file's headers match the template, so most of
      the file is explained by it,
    - the match is distinctive: at least one matched column belongs to
      no other template, or the template matches at least 2 more
      headers than every other template.

    Generic contact files (email, first name, last name, phone) match
    several templates equally and get no suggestion. Returns
    (slug, matched_count, header_count).
    """
    headers = {
        h.strip().strip("\ufeff").strip().casefold()
        for h in header
        if h and h.strip().strip("\ufeff").strip()
    }
    if len(headers) < _SUGGESTION_MIN_MATCHED:
        return None
    column_owners = collections.Counter()
    for tpl in TEMPLATES.values():
        for column in tpl["columns"]:
            column_owners[column["name"].casefold()] += 1
    scored = []
    for slug, tpl in TEMPLATES.items():
        names = {c["name"].casefold() for c in tpl["columns"]}
        matched = headers & names
        must_have = {name.casefold() for name in tpl["must_have"]}
        identifiers = _SUGGESTION_IDENTIFIERS.get(slug)
        must_ok = (
            bool(headers & identifiers)
            if identifiers
            else must_have <= headers
        )
        distinctive = sum(
            1 for name in matched if column_owners[name] == 1
        )
        scored.append((slug, len(matched), distinctive, must_ok))
    scored.sort(key=lambda item: (item[1], item[2]), reverse=True)
    slug, matched, distinctive, must_ok = scored[0]
    second_matched = scored[1][1] if len(scored) > 1 else 0
    if not must_ok or matched < _SUGGESTION_MIN_MATCHED:
        return None
    if matched / len(headers) < _SUGGESTION_MIN_FILE_COVERAGE:
        return None
    if distinctive < 1 and matched - second_matched < 2:
        return None
    if matched == second_matched and distinctive <= scored[1][2]:
        return None
    return slug, matched, len(headers)


TEMPLATE_PATTERNS = {
    c["pattern"]
    for t in (*TEMPLATES.values(), *EXAMPLES.values())
    for c in t["columns"]
    if c["pattern"]
}


def _violation(row, column, rule, message, value):
    return {
        "row": row,
        "column": column,
        "rule": rule,
        "severity": "error",
        "message": message,
        "value": value,
    }


# ---- parsing ----------------------------------------------------------------


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _table(raw_rows, authenticated=False):
    """Header + padded data rows from an iterator of value lists, with caps.

    The public checker keeps its smaller caps. Authenticated contract
    inference uses the same caps as authenticated runs, including the
    total-cell ceiling, so a large good file can still become a draft.
    """
    max_rows = engine.MAX_ROWS if authenticated else MAX_ROWS
    max_scanned_rows = engine.MAX_SCANNED_ROWS if authenticated else MAX_SCANNED_ROWS
    max_columns = engine.MAX_COLUMNS if authenticated else MAX_COLUMNS
    max_text_chars = engine.MAX_TEXT if authenticated else MAX_TEXT_CHARS
    max_cells = engine.MAX_CELLS if authenticated else None
    header = None
    rows = []
    chars = 0
    cells = 0
    for scanned, raw in enumerate(raw_rows, 1):
        if scanned > max_scanned_rows:
            if authenticated:
                raise CheckError(
                    f"This file has more than {max_scanned_rows:,} scanned "
                    "rows, blank rows included. Remove empty rows or split "
                    "the file."
                )
            raise CheckError(
                f"The free checker scans up to {MAX_SCANNED_ROWS} rows, "
                "blank rows included. Remove empty rows or split the file."
            )
        if len(raw) > MAX_RAW_WIDTH:
            if authenticated:
                raise CheckError(
                    f"Row {scanned} of the file has {len(raw)} cells; "
                    f"DataWatch reads up to {MAX_RAW_WIDTH:,} per row."
                )
            raise CheckError(
                f"Row {scanned} of the file has {len(raw)} cells; the free "
                f"checker reads up to {MAX_RAW_WIDTH} per row."
            )
        values = [_cell(v) for v in raw]
        if any(len(value) > engine.MAX_CELL for value in values):
            raise CheckError(f"A cell can have up to {engine.MAX_CELL:,} characters.")
        chars += sum(map(len, values))
        if chars > max_text_chars:
            if authenticated:
                raise CheckError(
                    f"The file holds more than {max_text_chars:,} characters "
                    "of cell text, which is more than DataWatch reads."
                )
            raise CheckError(
                f"The file holds more than {MAX_TEXT_CHARS:,} characters of "
                "cell text, which is more than the free checker reads."
            )
        if header is None:
            while values and not values[-1]:
                values.pop()
            if not values:
                continue
            if len(values) > max_columns:
                if authenticated:
                    raise CheckError(
                        f"A contract can have up to {max_columns} columns; "
                        f"this file has {len(values)}."
                    )
                raise CheckError(
                    f"The free checker reads up to {MAX_COLUMNS} columns; "
                    f"this file has {len(values)}."
                )
            if "" in values:
                raise CheckError(f"Column {values.index('') + 1} has no header name.")
            folded = [v.casefold() for v in values]
            dupes = sorted({v for v in values if folded.count(v.casefold()) > 1})
            if dupes:
                raise CheckError(
                    f"Duplicate column names in the header: {', '.join(dupes)}."
                )
            header = values
            continue
        if not any(values):
            continue
        if len(rows) >= max_rows:
            if authenticated:
                raise CheckError(
                    f"This file has more than {max_rows:,} data rows. "
                    "Split it into smaller files, then try again."
                )
            raise CheckError(
                f"The free checker reads up to {MAX_ROWS} data rows. Sign up to "
                "check larger files on a recurring contract."
            )
        width = len(header)
        cells += width
        if max_cells is not None and cells > max_cells:
            raise CheckError(
                f"This file has more than {max_cells:,} cells, including "
                "missing fields. Split it into smaller files, then try again."
            )
        if any(values[width:]):
            last = max(i for i, v in enumerate(values) if v) + 1
            raise CheckError(
                f"Data row {len(rows) + 1} has {last} fields but the header "
                f"has {width}. Add header names for the extra values or "
                "remove them."
            )
        rows.append((values + [""] * width)[:width])
    if header is None:
        raise CheckError("That file is empty.")
    if not rows:
        raise CheckError("That file has a header but no data rows.")
    return header, rows


def read_csv(data, authenticated=False, delimiter=None):
    # Shared decode with the authenticated paths: UTF-16 and UTF-8
    # BOMs, strict UTF-8, Windows-1252 fallback, binary refused.
    try:
        text, encoding = engine.decode_text_bytes(data)
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    if delimiter is None:
        delimiter = engine.sniff_delimiter(text)
    try:
        header, rows = _table(
            csv.reader(io.StringIO(text), delimiter=delimiter),
            authenticated=authenticated,
        )
    except csv.Error as e:  # e.g. a field over the csv module's size limit
        raise CheckError(f"Could not parse the CSV: {e}.") from None
    info = f"Encoding {encoding}, {DELIMITERS[delimiter]}-delimited"
    if delimiter == ";" and engine.normalize_decimal_commas(
        rows, engine.decimal_comma_columns(header, rows)
    ):
        info += ", decimal commas normalized to decimal points"
    return header, rows, info


def read_xlsx(data, authenticated=False):
    # Shared parser with the authenticated paths (engine.xlsx_sheet):
    # decompression budget, first sheet only, read-only/data-only so
    # formulas yield cached values and macros never run. The free checker
    # then applies its own smaller table caps.
    try:
        with engine.xlsx_sheet(data) as (title, raw_rows):
            header, rows = _table(raw_rows, authenticated=authenticated)
    except CheckError:
        raise
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    return header, rows, f'Sheet "{title}" (first sheet only)'


def read_json(data, authenticated=False):
    # Shared parser with the authenticated paths (engine.parse_json_bytes):
    # flat objects only, nested values refused, keys become columns in
    # first-seen order. The free checker applies its own smaller caps.
    try:
        header, dict_rows, kind = engine.parse_json_bytes(
            data,
            max_rows=engine.MAX_ROWS if authenticated else MAX_ROWS,
            max_scanned=(
                engine.MAX_SCANNED_ROWS if authenticated else MAX_SCANNED_ROWS
            ),
            max_header=engine.MAX_COLUMNS if authenticated else MAX_COLUMNS,
            max_cells=engine.MAX_CELLS if authenticated else None,
            max_text=engine.MAX_TEXT if authenticated else MAX_TEXT_CHARS,
        )
    except ValueError as exc:
        raise CheckError(str(exc)) from None
    folded = [name.casefold() for name in header]
    dupes = sorted({name for name in header if folded.count(name.casefold()) > 1})
    if dupes:
        raise CheckError(
            f"Duplicate column names in the header: {', '.join(dupes)}."
        )
    rows = [[row[name] for name in header] for row in dict_rows]
    label = "JSON array of objects" if kind == "json" else "NDJSON"
    return header, rows, label


def read_upload(filename, data):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".csv":
        if data[:2] == b"PK":
            raise CheckError("That file is a zip archive, not a CSV.")
        return read_csv(data)
    if ext == ".xlsx":
        if data[:2] != b"PK":
            raise CheckError("That file is not a valid XLSX workbook.")
        return read_xlsx(data)
    if ext in (".json", ".ndjson"):
        if engine.sniff_json_kind(data) is None:
            raise CheckError(
                "That file is not valid JSON. Upload a JSON array of "
                "objects or NDJSON (one object per line)."
            )
        return read_json(data)
    if engine.sniff_json_kind(data) is not None:
        return read_json(data)
    raise CheckError(
        "Upload a .csv, .xlsx, .json, or .ndjson file. Other formats "
        "(including .xls and .xlsm) are not accepted."
    )


def read_paste(text):
    """Pasted checker text: same parsers and caps as an upload.

    JSON and NDJSON are sniffed from the content, like the authenticated
    paste path; anything else goes through the CSV reader, whose delimiter
    sniffing covers TSV. Returns (header, rows, source_info, filename).
    """
    if len(text) > MAX_TEXT_CHARS:
        raise CheckError(
            f"Pasted text can have up to {MAX_TEXT_CHARS:,} characters. "
            "Upload it as a file or split it into smaller pieces."
        )
    data = text.encode("utf-8")
    kind = engine.sniff_json_kind(data)
    if kind is not None:
        header, rows, source_info = read_json(data)
        return header, rows, source_info, f"pasted.{kind}"
    header, rows, source_info = read_csv(data)
    return header, rows, source_info, "pasted.csv"


# ---- contracts and checks -----------------------------------------------------


def _identity_column(name):
    # Token match, not substring: order_id and customer email count,
    # valid, paid, and grid do not.
    tokens = re.split(r"[^a-z0-9]+", name.casefold())
    return any(t in ("id", "email", "sku", "code") for t in tokens)


def infer_contract(name, header, rows):
    columns = []
    for idx, col in enumerate(header):
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        col_type = next(
            (
                t
                for t in ("integer", "number", "date", "email", "boolean")
                if filled and all(engine.type_is_valid(v, t) for v in filled)
            ),
            "string",
        )
        identity = _identity_column(col)
        columns.append(
            _col(
                col,
                col_type,
                required=bool(values) and len(filled) == len(values),
                unique=identity and bool(filled) and len(set(filled)) == len(filled),
            )
        )
    return {"name": name, "columns": columns}


def suggest_checks(header, rows, contract):
    """Stricter checks worth offering on an inferred contract.

    Inference only asserts what this one file already satisfies, so a
    dirty first file can pass clean: blanks make a column not required,
    a negative amount sets no minimum. These heuristics name the checks
    a person would probably want, with the counts behind each one. They
    are suggestions only, never applied unless the visitor picks them.
    Order is deterministic (contract column order, then required,
    minimum, unique) so a re-run form can reference them by index.
    """
    by_name = {c["name"]: c for c in contract["columns"]}
    suggestions = []
    for idx, name in enumerate(header):
        col = by_name.get(name)
        if col is None:
            continue
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        blanks = len(values) - len(filled)
        if not col["required"] and blanks and len(filled) > blanks:
            suggestions.append(
                {
                    "column": name,
                    "rule": "required",
                    "label": f"Require {name} on every row",
                    "reason": (
                        f"{len(filled)} of {len(values)} rows have a value; "
                        f"{blanks} {'is' if blanks == 1 else 'are'} blank."
                    ),
                }
            )
        if col["type"] in ("integer", "number") and col["min"] is None:
            negatives = sum(1 for v in filled if _num(v) is not None and _num(v) < 0)
            if negatives:
                suggestions.append(
                    {
                        "column": name,
                        "rule": "min",
                        "label": f"Require {name} to be at least 0",
                        "reason": (
                            f"{negatives} of {len(filled)} values "
                            f"{'is' if negatives == 1 else 'are'} negative."
                        ),
                    }
                )
        identity = _identity_column(name)
        if identity and not col["unique"] and filled:
            dupes = len(filled) - len(set(filled))
            if dupes:
                suggestions.append(
                    {
                        "column": name,
                        "rule": "unique",
                        "label": f"Require {name} to be unique",
                        "reason": (
                            f"{dupes} value{'s repeat' if dupes != 1 else ' repeats'} "
                            f"across {len(filled)} filled rows."
                        ),
                    }
                )
    return suggestions


def apply_suggestions(contract, suggestions, indexes):
    """Copy of contract with the picked suggestions applied, plus labels."""
    picked = [
        suggestions[i] for i in dict.fromkeys(indexes) if 0 <= i < len(suggestions)
    ]
    columns = [dict(c) for c in contract["columns"]]
    by_name = {c["name"]: c for c in columns}
    for s in picked:
        col = by_name.get(s["column"])
        if col is None:
            continue
        if s["rule"] == "required":
            col["required"] = True
        elif s["rule"] == "min":
            col["min"] = 0
        elif s["rule"] == "unique":
            col["unique"] = True
    updated = {"name": contract["name"], "columns": columns}
    if contract.get("cross_rules"):
        updated["cross_rules"] = [dict(r) for r in contract["cross_rules"]]
    if contract.get("expected_lists"):
        updated["expected_lists"] = {
            name: list(values)
            for name, values in contract["expected_lists"].items()
        }
    return updated, [s["label"] for s in picked]


def run_check(template_slug, filename, header, rows, contract=None):
    info = []
    if _entry(template_slug) is not None:
        tpl = _entry(template_slug)
        by_fold = {c["name"].casefold(): c["name"] for c in tpl["columns"]}
        mapping = {
            i: by_fold[h.casefold()]
            for i, h in enumerate(header)
            if h.casefold() in by_fold
        }
        present = set(mapping.values())
        contract = {
            "name": tpl["name"],
            "columns": [
                dict(c)
                for c in tpl["columns"]
                if c["name"] in present or c["name"] in tpl["must_have"]
            ],
        }
        # Cross-field rules ride along only when every column they
        # reference is being checked; a rule about an absent optional
        # column cannot be judged and the absent column is already
        # disclosed above.
        checked = {c["name"] for c in contract["columns"]}
        rules = [
            dict(rule)
            for rule in tpl.get("cross_rules") or []
            if all(
                name in checked
                for name in engine.cross_rule_columns(rule)
            )
        ]
        if rules:
            contract["cross_rules"] = rules
        keyed = [{mapping[i]: v for i, v in enumerate(r) if i in mapping} for r in rows]
        absent = [c["name"] for c in tpl["columns"] if c["name"] not in present]
        extra = [h for i, h in enumerate(header) if i not in mapping]
        if absent:
            info.append("Contract columns not in this file, so not checked: " + ", ".join(absent))
        if extra:
            info.append("File columns the template does not check: " + ", ".join(extra))
        limit, note = tpl.get("row_note", (None, None))
        if limit and len(rows) > limit:
            info.append(note)
    else:
        if contract is None:
            stem = os.path.splitext(os.path.basename(filename or ""))[0][:100]
            contract = infer_contract(stem or "Inferred contract", header, rows)
        keyed = [dict(zip(header, r)) for r in rows]

    counts = engine.ViolationCounts()
    result = engine.validate(keyed, contract, counts=counts)
    checks = (_entry(template_slug) or {}).get("checks")
    if checks and keyed and keyed[0]:
        _, extra_checks = checks(keyed, counts)
        result.update(counts.result())
        result["violations"].sort(key=lambda v: v["row"] or 0)
        result["checks_run"] += extra_checks
        errors = counts.total
        result["summary"]["errors"] = errors
        result["passed"] = errors == 0
        result["score"] = max(
            0.0, round(100 * (1 - errors / max(1, result["checks_run"])), 1)
        )
        for column, stats in result["column_stats"].items():
            stats["violations"] = counts.columns[column]
    return contract, result, info


# ---- pending contract ("save as recurring contract") ---------------------------


def _compact(contract):
    # Keep only set keys so the save form's hidden field stays small.
    # Identity checks, not `in`: a minimum of 0 is a real rule and
    # 0 == False would silently drop it.
    compact = {
        "name": contract["name"],
        "columns": [
            {k: v for k, v in c.items() if v is not None and v is not False}
            for c in contract["columns"]
        ],
    }
    if contract.get("cross_rules"):
        compact["cross_rules"] = [dict(r) for r in contract["cross_rules"]]
    if contract.get("expected_lists"):
        compact["expected_lists"] = {
            name: list(values)
            for name, values in contract["expected_lists"].items()
        }
    return compact


def _limit(value, col_type):
    """A whitelisted min/max: a finite number, or an ISO date string
    for a date column. Anything else becomes no limit."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    if col_type == "date" and isinstance(value, str):
        try:
            datetime.datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None
        return value
    return None


_CROSS_RULE_KEYS = {
    "date_order": ("kind", "left", "right", "severity"),
    "compare": ("kind", "left", "op", "right", "tolerance", "severity"),
    "product": (
        "kind", "left", "right", "result",
        "tolerance", "relative_tolerance", "severity",
    ),
    "required_if": (
        "kind", "when_column", "when_value", "column", "severity",
    ),
    "sum_equals": (
        "kind", "column", "expected", "expected_column", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "balance": (
        "kind", "left", "right", "tolerance",
        "filter_column", "filter_values", "severity",
    ),
    "total_band": (
        "kind", "column", "min", "max",
        "filter_column", "filter_values", "severity",
    ),
    "row_count_band": ("kind", "min_rows", "max_rows", "severity"),
    "group_unique": (
        "kind", "column", "group_by",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_sum_equals": (
        "kind", "column", "group_by", "expected", "expected_column",
        "tolerance", "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
    "group_count_band": (
        "kind", "group_by", "min_rows", "max_rows",
        "filter_column", "filter_values",
        "expected_groups", "expected_list", "strict_groups", "severity",
    ),
}


def cross_rule_keys(kind):
    """Whitelisted keys for a cross-rule kind, or None if unknown."""
    return _CROSS_RULE_KEYS.get(kind)


def sanitize_expected_lists(raw):
    """Whitelisted named expected lists from untrusted input.

    Keeps only well-shaped name-to-values entries within the
    contract caps; anything else is dropped, and a rule that
    referenced a dropped list is dropped whole by
    sanitize_cross_rules rather than silently weakened.
    """
    if not isinstance(raw, dict):
        return {}
    lists = {}
    for name, values in list(raw.items())[:engine.MAX_EXPECTED_LISTS]:
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= engine.MAX_EXPECTED_LIST_NAME
            or name != name.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
            or engine.group_values_problem(values)
        ):
            continue
        lists[name] = list(values)
    return lists


def sanitize_cross_rules(raw_rules, column_names, list_names=None):
    """Whitelisted cross-field rules referencing kept columns only.

    Rules with an unknown kind, unknown columns, or nonsense values
    are dropped, matching how untrusted columns are handled; the
    surviving rules still go through engine.validate_contract with
    the rest of the contract. A grouped rule referencing a named
    expected list survives only when that list survived too
    (list_names); dropping just the reference would silently
    weaken the rule, so the rule drops whole.
    """
    if not isinstance(raw_rules, list):
        return []
    rules = []
    for raw in raw_rules[:engine.MAX_CROSS_RULES]:
        if not isinstance(raw, dict):
            continue
        keys = _CROSS_RULE_KEYS.get(raw.get("kind"))
        if keys is None:
            continue
        if (
            ("expected_groups" in raw or "expected_list" in raw
             or "strict_groups" in raw)
            and "expected_groups" not in keys
        ) or (
            raw.get("strict_groups") is True
            and not raw.get("expected_groups")
            and not raw.get("expected_list")
        ) or (
            raw.get("expected_groups") and raw.get("expected_list")
        ) or (
            raw.get("expected_list")
            and raw.get("expected_list") not in (list_names or set())
        ):
            # Stripping expected/strict data would silently
            # weaken the rule; drop it whole instead.
            continue
        rule = {
            key: raw.get(key)
            for key in keys
            if raw.get(key) is not None
            and (key != "severity" or raw.get(key) == "warning")
            and (key != "strict_groups" or raw.get(key) is True)
        }
        if any(
            name not in column_names
            for name in engine.cross_rule_columns(rule)
        ):
            continue
        rules.append(rule)
    return rules


def sanitize_contract(raw):
    """Rebuild a contract from untrusted input using whitelisted keys only."""
    if not isinstance(raw, dict) or not isinstance(raw.get("columns"), list):
        return None
    columns, seen = [], set()
    for c in raw["columns"][:MAX_COLUMNS]:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name", "")).strip()[:100]
        if not name or name in seen:
            continue
        seen.add(name)
        allowed = c.get("allowed")
        col_type = c.get("type") if c.get("type") in TYPES else "string"
        columns.append(
            {
                "name": name,
                "type": col_type,
                "required": c.get("required") is True,
                "unique": c.get("unique") is True,
                "min": _limit(c.get("min"), col_type),
                "max": _limit(c.get("max"), col_type),
                "pattern": c.get("pattern")
                if c.get("pattern") in TEMPLATE_PATTERNS
                else None,
                "allowed": [str(a)[:200] for a in allowed[:100]]
                if isinstance(allowed, list) and allowed
                else None,
            }
        )
    for column, raw_column in zip(columns, raw["columns"]):
        if (
            isinstance(raw_column, dict)
            and raw_column.get("date_format") in engine.DATE_FORMATS
            and column["type"] == "date"
        ):
            column["date_format"] = raw_column["date_format"]
        if isinstance(raw_column, dict) and raw_column.get("severity") == "warning":
            column["severity"] = "warning"
        if isinstance(raw_column, dict) and "severity_rules" in raw_column:
            raw_overrides = raw_column["severity_rules"]
            if not isinstance(raw_overrides, dict) or any(
                kind not in engine.SEVERITY_RULES
                or value not in engine.SEVERITIES
                for kind, value in raw_overrides.items()
            ):
                # Never silently drop an override: dropping an error
                # override on a warning column would downgrade a
                # failing rule to a warning without anyone choosing it.
                return None
            overrides = {
                kind: value
                for kind, value in raw_overrides.items()
                if value != column.get("severity", "error")
            }
            if overrides:
                column["severity_rules"] = overrides
    if not columns:
        return None
    for column in columns:
        low, high = column["min"], column["max"]
        if low is not None and high is not None and low > high:
            return None
    contract = {
        "name": str(raw.get("name") or "").strip()[:engine.MAX_NAME] or "Checked file",
        "columns": columns,
    }
    lists = sanitize_expected_lists(raw.get("expected_lists"))
    if raw.get("expected_lists") is not None and (
        lists != raw.get("expected_lists")
    ):
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect; refuse
        # the contract instead of dropping protection quietly.
        return None
    raw_rules = raw.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and (
            (
                rule.get("expected_list")
                and rule.get("expected_list") not in lists
            )
            or (
                rule.get("expected_groups")
                and rule.get("expected_list")
            )
        )
        for rule in raw_rules
    ):
        return None
    rules = sanitize_cross_rules(raw_rules, seen, set(lists))
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=contract["name"], check_patterns=True)
    except ValueError:
        return None
    return contract


def claim_pending_contract(db_path, user_id):
    """After login/register: turn a pending contract into a dataset.
    Returns the dataset URL, or None when there is nothing pending.

    The session cookie carries only a random token; the contract waits in
    the database, is deleted on claim, and is ignored once expired."""
    token = session.pop("pending_contract_token", None)
    if not isinstance(token, str):
        return None
    contract = sanitize_contract(
        store.take_pending_contract(db_path, token, time.time())
    )
    if contract is None:
        return None
    try:
        return _create_dataset(db_path, user_id, contract)
    except store.QuotaExceeded:
        # At the dataset quota the pending contract cannot be saved.
        # Login still succeeds; the user frees a dataset and re-checks.
        return None


def _create_dataset(db_path, user_id, contract):
    dataset_id = store.create_dataset(db_path, user_id, contract["name"], contract)
    return url_for("dataset_detail", dataset_id=dataset_id)


# ---- routes -------------------------------------------------------------------


def _form_page(template_name, slug=None, error=None, status=200):
    tpl = TEMPLATES.get(slug)
    ex = EXAMPLES.get(slug)
    required_contract = template_contract(slug, "required") if tpl else None
    return render_template(
        template_name,
        templates=TEMPLATES,
        examples=EXAMPLES,
        slug=slug,
        tpl=tpl,
        ex=ex,
        error=error,
        max_rows=MAX_ROWS,
        save_json=(
            json.dumps(_compact(template_contract(slug)))
            if tpl
            else json.dumps(_compact(example_contract(slug)))
            if ex
            else None
        ),
        save_required_json=(
            json.dumps(_compact(required_contract)) if required_contract else None
        ),
        template_total_columns=len(tpl["columns"]) if tpl else 0,
        template_required_columns=(
            len(required_contract["columns"]) if required_contract else 0
        ),
    ), status


def landing():
    return _form_page("landing.html")


def _rate_limited():
    # Throttle per session cookie. The app does not trust client IP headers
    # (no proxy-fix config), and clearing cookies bypasses this limit, so it
    # only slows one well-behaved visitor. The process-wide gate (_admit:
    # concurrency plus CHECKER_GLOBAL_HOURLY) is what bounds total volume,
    # alongside the size, row, and column caps.
    limit = current_app.config.get("CHECKER_RATE_LIMIT", 20)
    now = time.time()
    recent = [t for t in session.get("check_times", []) if now - t < 3600]
    if len(recent) >= limit:
        session["check_times"] = recent
        return True
    session["check_times"] = recent + [now]
    return False


_gate_lock = threading.Lock()


def _gate():
    # Process-wide state for POST /check. Production runs one gunicorn worker
    # with several threads, so per-app state plus a lock covers every request.
    return current_app.extensions.setdefault(
        "checker_gate", {"active": 0, "times": collections.deque()}
    )


def _admit():
    """Nonblocking: take a check slot, or return the reason there is none.
    CHECKER_MAX_CONCURRENT leaves the other threads free for the dashboard;
    CHECKER_GLOBAL_HOURLY caps admitted checks across all visitors."""
    max_active = current_app.config.get("CHECKER_MAX_CONCURRENT", 2)
    hourly = current_app.config.get("CHECKER_GLOBAL_HOURLY", 600)
    now = time.monotonic()
    with _gate_lock:
        gate = _gate()
        times = gate["times"]
        while times and now - times[0] >= 3600:
            times.popleft()
        if len(times) >= hourly:
            return (
                "The free checker has reached its hourly limit. Please try again later."
            )
        if gate["active"] >= max_active:
            return "The checker is busy right now. Please try again in a moment."
        gate["active"] += 1
        times.append(now)
    return None


def _release():
    with _gate_lock:
        _gate()["active"] -= 1


@bp.after_request
def _no_store(resp):
    # Check results echo the visitor's rows; keep them out of every cache.
    if request.method == "POST" and request.endpoint == "checker.check":
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Pragma"] = "no-cache"
    return resp


@bp.route("/check", methods=["GET", "POST"])
def check():
    if request.method == "GET":
        return _form_page("check.html")
    slug = request.form.get("template", "infer")
    slug = slug if _entry(slug) is not None else None
    page = "example.html" if slug in EXAMPLES else "check.html"
    if _rate_limited():
        return _form_page(
            page,
            slug,
            "You have run a lot of checks this hour. "
            "Please wait a while and try again.",
            429,
        )
    busy = _admit()
    if busy:
        return _form_page(page, slug, busy, 429)
    try:
        return _check_upload(page, slug)
    except engine.ValidationBusy as exc:
        return _form_page(page, slug, str(exc), 429)
    finally:
        _release()


@engine.validation_job
def _check_upload(page, slug):
    upload = request.files.get("file")
    has_upload = bool(upload and upload.filename)
    paste_text = request.form.get("paste_text", "")
    has_paste = bool(paste_text.strip())
    if has_upload and has_paste:
        return _form_page(
            page, slug, "Choose a file or paste text, not both.", 400
        )
    if not has_upload and not has_paste:
        return _form_page(
            page,
            slug,
            "Choose a CSV, XLSX, JSON, or NDJSON file, or paste CSV, "
            "TSV, JSON, or NDJSON text to check.",
            400,
        )
    # A re-run with suggested checks posts the inferred contract back
    # with the rows serialized as CSV. The contract is untrusted input
    # and goes through the same whitelist as a saved contract; it only
    # ever checks the visitor's own rows, which are still not stored.
    contract = None
    applied = []
    raw_contract = request.form.get("contract_json", "") if slug is None else ""
    try:
        if has_upload:
            header, rows, source_info = read_upload(upload.filename, upload.read())
            filename = engine.shorten(upload.filename, engine.MAX_FILENAME)
        elif raw_contract:
            # Re-run rows were serialized as comma CSV by the result
            # page; force that dialect so semicolons or tabs inside
            # values cannot split columns on the way back in.
            header, rows, source_info = read_csv(
                paste_text.encode("utf-8"), delimiter=","
            )
            filename = engine.shorten(
                request.form.get("filename", "") or "pasted.csv",
                engine.MAX_FILENAME,
            )
        else:
            header, rows, source_info, filename = read_paste(paste_text)
    except CheckError as e:
        return _form_page(page, slug, str(e), 400)
    if raw_contract:
        try:
            parsed = (
                json.loads(raw_contract)
                if len(raw_contract) <= SAVE_FIELD_MAX
                else None
            )
        except (ValueError, RecursionError):
            parsed = None
        contract = sanitize_contract(parsed)
        if contract is None:
            return _form_page(
                page,
                slug,
                "That contract could not be read. Check the file again.",
                400,
            )
        indexes = []
        for value in request.form.getlist("apply_suggestion"):
            try:
                indexes.append(int(value))
            except ValueError:
                continue
        contract, applied = apply_suggestions(
            contract, suggest_checks(header, rows, contract), indexes
        )
    try:
        contract, result, info = run_check(
            slug, filename, header, rows, contract=contract
        )
    except ValueError as exc:
        return _form_page(page, slug, str(exc), 400)
    suggestion = suggest_template(header) if slug is None else None
    bad = result["bad_rows"]
    payload = {
        "header": header,
        "rows": rows,
        "bad": bad,
        "violations": [
            [v["row"] or "", v["column"], v["rule"], v["message"], v["value"] or ""]
            for v in result["violations"]
        ],
    }
    if result["violations_truncated"]:
        payload["violations"].append(["", "", "truncated", engine.truncation_notice(result), ""])
    inferred = slug is None
    suggestions = suggest_checks(header, rows, contract) if inferred else []
    rerun_csv = ""
    if inferred and suggestions:
        # Rows are never stored, so the re-run form carries them back
        # as CSV text in the page, under the same caps on the way in.
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(header)
        writer.writerows(rows)
        rerun_csv = buf.getvalue()
    return render_template(
        "check_result.html",
        templates=TEMPLATES,
        tpl=_entry(slug),
        slug=slug,
        filename=filename,
        result=result,
        contract=contract,
        save_json=json.dumps(_compact(contract)),
        info=info,
        source_info=source_info,
        payload=payload,
        bad_count=len(bad),
        shown=result["violations"][:200],
        suggestion_slug=suggestion[0] if suggestion else None,
        suggestion_tpl=TEMPLATES[suggestion[0]] if suggestion else None,
        suggestion_matched=suggestion[1] if suggestion else 0,
        suggestion_headers=suggestion[2] if suggestion else 0,
        inferred=inferred,
        check_suggestions=suggestions,
        applied_suggestions=applied,
        rerun_csv=rerun_csv,
        contract_json=json.dumps(_compact(contract)),
    )


@bp.route("/check/<slug>")
def template_page(slug):
    if slug not in TEMPLATES:
        abort(404)
    return _form_page("check.html", slug)


@bp.route("/examples")
def examples_index():
    return render_template(
        "examples.html",
        examples=EXAMPLES,
        canonical_url=public_base() + "/examples",
    )


@bp.route("/examples/<slug>")
def example_page(slug):
    if slug not in EXAMPLES:
        abort(404)
    return _form_page("example.html", slug)


@bp.route("/examples/<slug>/sample.csv")
def example_sample(slug):
    ex = EXAMPLES.get(slug)
    if ex is None:
        abort(404)
    return Response(
        ex["sample"],
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{slug}-sample.csv"'
        },
    )


@bp.route("/check/save", methods=["POST"])
def save():
    # The checked contract comes back in the form, not the session cookie, so
    # a 100-column contract cannot overflow the cookie. It is untrusted input:
    # sanitize_contract keeps whitelisted keys, types, and patterns only.
    raw = request.form.get("contract", "")
    try:
        contract = (
            sanitize_contract(json.loads(raw)) if len(raw) <= SAVE_FIELD_MAX else None
        )
    except (ValueError, RecursionError):  # bad or deeply nested JSON
        contract = None
    form_slug = request.form.get("template", "")
    if contract is None and form_slug not in EXAMPLES:
        # Example saves rebuild server-side below and never read the
        # hidden field, so a missing or garbled field cannot block them.
        return redirect(url_for("checker.check"))
    form_variant = request.form.get("template_variant", "")
    if form_slug in EXAMPLES:
        # Example-page save: rebuild the full example contract
        # server-side, whatever the hidden form field carried.
        contract = example_contract(form_slug)
        session.pop("measurement_template_variant", None)
    elif form_slug in TEMPLATES and form_variant in TEMPLATE_VARIANTS:
        # Template-page save: rebuild the chosen variant server-side so
        # the saved contract always matches the disclosed column count,
        # whatever the hidden form field carried.
        variant_contract = template_contract(form_slug, form_variant)
        if variant_contract is None:
            return _form_page(
                "check.html",
                form_slug,
                "That template has no required-only contract. "
                "Save the full template, or trim it in the builder.",
                400,
            )
        contract = variant_contract
        session["measurement_template_variant"] = form_variant
    else:
        session.pop("measurement_template_variant", None)
    if _entry(form_slug) is not None or form_slug == "inferred":
        session["measurement_last_slug"] = form_slug
        session["measurement_template_slug"] = form_slug
    db_path = current_app.config["DB_PATH"]
    if session.get("user_id"):
        try:
            return redirect(_create_dataset(db_path, session["user_id"], contract))
        except store.QuotaExceeded as exc:
            return _form_page("check.html", error=str(exc), status=400)
    old = session.pop("pending_contract_token", None)
    if isinstance(old, str):
        store.take_pending_contract(db_path, old, time.time())
    token = secrets.token_urlsafe(32)
    now = time.time()
    if not store.add_pending_contract(
        db_path, token, _compact(contract), now + PENDING_TTL, now, PENDING_MAX_LIVE
    ):
        return _form_page(
            "check.html",
            error="Too many contracts are waiting to be saved right now. "
            "Create an account first, then check and save the file again.",
            status=429,
        )
    session["pending_contract_token"] = token
    return redirect(url_for("register"))


_DEFAULT_PUBLIC_HOSTS = "datawatch.40.160.149.104.nip.io,localhost,127.0.0.1"
_PUBLIC_HOSTNAME = r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.?"


def public_base():
    """Canonical origin for public URLs, without a trailing slash.

    Caddy terminates TLS, so request.url_root says http. Forwarded headers
    are deliberately not trusted. DATAWATCH_BASE_URL (for example
    https://datawatch.example) wins when it is a valid http(s) origin;
    otherwise use DATAWATCH_URL_SCHEME (default https) and an allowlisted host.
    """
    base = os.environ.get("DATAWATCH_BASE_URL", "").strip().rstrip("/")
    if base:
        try:
            parts = urlsplit(base)
            if (
                parts.scheme in ("http", "https")
                and parts.hostname
                and parts.username is None
                and not (parts.path or parts.query or parts.fragment)
                and not any(char.isspace() or ord(char) < 32 for char in base)
                and "\\" not in parts.netloc
                and (parts.port is None or parts.port > 0)
            ):
                return base
        except ValueError:
            pass
        current_app.logger.warning("event=invalid_base_url")
    scheme = os.environ.get("DATAWATCH_URL_SCHEME", "https").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "https"
    configured = os.environ.get("DATAWATCH_ALLOWED_HOSTS", _DEFAULT_PUBLIC_HOSTS)
    allowed = [
        host for entry in configured.split(",")
        if re.fullmatch(_PUBLIC_HOSTNAME, host := entry.strip().lower())
    ] or _DEFAULT_PUBLIC_HOSTS.split(",")
    host = request.headers.get("Host") or request.host
    hostname, separator, port = host.lower().partition(":")
    valid_port = not separator or (
        re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) <= 65535
    )
    if hostname in allowed and valid_port:
        return f"{scheme}://{host}"
    fallback = next(
        (host for host in allowed if host.rstrip(".") not in ("localhost", "127.0.0.1")),
        allowed[0],
    )
    return f"{scheme}://{fallback}"


@bp.app_context_processor
def _public_base_context():
    return {
        "public_base": public_base,
        "describe_cross_rule": engine.describe_cross_rule,
    }


def _public_urls():
    root = public_base()
    return [
        root + p
        for p in (
            "/",
            "/check",
            *(f"/check/{s}" for s in TEMPLATES),
            "/examples",
            *(f"/examples/{s}" for s in EXAMPLES),
            "/api-docs",
            "/changelog",
            "/privacy",
            "/terms",
            "/accessibility",
            "/beta-terms",
            "/account-help",
        )
    ]


@bp.route("/api-docs")
def api_docs():
    return render_template(
        "api_docs.html", canonical_url=public_base() + "/api-docs"
    )


@bp.route("/accessibility")
def accessibility_page():
    return render_template(
        "accessibility.html",
        canonical_url=public_base() + "/accessibility",
    )


@bp.route("/changelog")
def changelog_page():
    return render_template(
        "changelog.html",
        entries=changelog.ENTRIES,
        canonical_url=public_base() + "/changelog",
    )


@bp.route("/robots.txt")
def robots():
    body = f"User-agent: *\nAllow: /\nSitemap: {public_base()}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@bp.route("/sitemap.xml")
def sitemap():
    urls = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in _public_urls())
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'
    )
    return Response(body, mimetype="application/xml")
