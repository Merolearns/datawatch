"""CRM and audience vendor templates for the free checker (track MX).

The Salesforce contacts, Salesforce leads, and Mailchimp audience
template definitions: their extra row checks and registry entries.
checker_templates re-exports every name here so existing callers
are unchanged. checker_templates_crm is canonical for patching
these names.
"""

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _violation,
)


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


CRM_TEMPLATES = {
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
}
