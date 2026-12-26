"""Back-office vendor templates for the free checker (track MT).

The NetSuite template definition lives in
checker_templates_netsuite, the Klaviyo definition lives in
checker_templates_klaviyo, and the Square definition and the
shared template helpers (_violation, _col, _num, _parses)
live in checker_templates_items; the Gusto row checks live
in checker_templates_gusto. Every name is
re-exported here, and BACKOFFICE_TEMPLATES merges their
registry entries, so existing callers are unchanged.
checker_templates_netsuite is canonical for patching the
NetSuite names; checker_templates_items is canonical for the
helpers and the Square names; checker_templates_gusto is
canonical for the Gusto checks, with the patch asymmetry
stated in that leaf;
checker_templates_klaviyo is canonical for the Klaviyo names.
"""

from checker_templates_items import (  # noqa: F401  (re-exported)
    ITEMS_TEMPLATES,
    _col,
    _gusto_checks,
    _num,
    _parses,
    _square_checks,
    _violation,
)

from checker_templates_klaviyo import (  # noqa: F401  (re-exported)
    KLAVIYO_TEMPLATES,
    _KLAVIYO_CONSENT,
    _klaviyo_checks,
)

from checker_templates_netsuite import (  # noqa: F401  (re-exported)
    NETSUITE_TEMPLATES,
    _netsuite_checks,
)


BACKOFFICE_TEMPLATES = {
    **NETSUITE_TEMPLATES,
    **KLAVIYO_TEMPLATES,
    **ITEMS_TEMPLATES,
}
