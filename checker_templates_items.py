"""Square and Gusto vendor templates for the free checker (track ND).

The Square item library and Gusto team member template
definitions: their extra row checks and registry entries, plus
the shared template helpers (_violation, _col, _num, _parses)
that every checker template group uses. checker_templates_backoffice
re-exports every name here so existing callers are unchanged.
checker_templates_items is canonical for patching these names.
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


def _num(value):
    try:
        return float(value)
    except ValueError:
        return None


def _parses(value, fmt):
    try:
        datetime.datetime.strptime(value, fmt)
        return True
    except ValueError:
        return False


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


ITEMS_TEMPLATES = {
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
