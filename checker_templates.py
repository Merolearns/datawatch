"""Vendor template definitions for the free checker (track GF).

Extracted verbatim from checker.py: the per-vendor column contracts,
their extra row checks, and the TEMPLATES registry. checker.py
re-exports every name here so existing callers are unchanged.
checker_templates is canonical for patching these names.
"""

import datetime


def _violation(row, column, rule, message, value):
    return {
        "row": row,
        "column": column,
        "rule": rule,
        "severity": "error",
        "message": message,
        "value": value,
    }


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
