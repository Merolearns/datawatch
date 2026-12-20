"""Vendor template definitions for the free checker (track GF).

Extracted verbatim from checker.py: the per-vendor column contracts,
their extra row checks, and the TEMPLATES registry. checker.py
re-exports every name here so existing callers are unchanged.
checker_templates is canonical for patching these names.
The NetSuite, Klaviyo, Square, and Gusto definitions and the
shared helpers live in checker_templates_backoffice and are
re-exported here. The Xero and QuickBooks Online customers and
vendors definitions live in checker_templates_accounting and are
re-exported here. The Salesforce contacts and leads and Mailchimp
audience definitions live in checker_templates_crm and are
re-exported here. The Shopify, HubSpot, QuickBooks Online
journal, and WooCommerce definitions live in
checker_templates_core and are re-exported here.
"""

from checker_templates_backoffice import (  # noqa: F401  (re-exported)
    BACKOFFICE_TEMPLATES,
    _KLAVIYO_CONSENT,
    _col,
    _gusto_checks,
    _klaviyo_checks,
    _netsuite_checks,
    _num,
    _parses,
    _square_checks,
    _violation,
)

from checker_templates_accounting import (  # noqa: F401  (re-exported)
    ACCOUNTING_TEMPLATES,
    _qbo_name_check,
    _xero_checks,
)

from checker_templates_crm import (  # noqa: F401  (re-exported)
    CRM_TEMPLATES,
    _full_name_check,
    _mailchimp_checks,
)

from checker_templates_core import (  # noqa: F401  (re-exported)
    CORE_TEMPLATES,
    TF,
    WOOCOMMERCE_TEMPLATES,
    _WOO_TYPES,
    _journal_checks,
    _shopify_checks,
    _woocommerce_checks,
)


TEMPLATES = {
    **CORE_TEMPLATES,
    **CRM_TEMPLATES,
    **WOOCOMMERCE_TEMPLATES,
    **ACCOUNTING_TEMPLATES,
    **BACKOFFICE_TEMPLATES,
}
