"""Contacts vendor template for the free checker (track MZ).

The HubSpot contacts template definition and registry entry.
checker_templates re-exports every name here so existing callers
are unchanged. checker_templates_core is canonical for patching
the names that live here. The Shopify product definition lives in
checker_templates_shopify (track NS), the WooCommerce product
definition lives in checker_templates_woo (track NH), and the
QuickBooks Online journal definition lives in
checker_templates_journal (track NU); all three are re-exported
here, so the combined registry in checker_templates keeps its
established order, with the WooCommerce entry after the CRM group.
"""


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

from checker_templates_journal import (  # noqa: F401  (re-exported)
    JOURNAL_TEMPLATES,
    _journal_checks,
)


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
    **JOURNAL_TEMPLATES,
}
