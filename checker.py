"""Public front door: landing page, free anonymous checker, template pages.

Uploaded rows are never stored: the file is parsed and validated in memory,
and the downloads are built in the browser from the result page. Only when a
visitor chooses "save as recurring contract" is the contract (column names
and rules, no rows) stored, briefly, until they sign in or sign up.
"""

import engine
import examples as _examples
from checker_routes import bp  # noqa: E402,F401  (blueprint, re-exported)
from checker_parsing import (  # noqa: E402,F401  (re-exported)
    CheckError,
    DELIMITERS,
    MAX_COLUMNS,
    MAX_RAW_WIDTH,
    MAX_ROWS,
    MAX_SCANNED_ROWS,
    MAX_TEXT_CHARS,
    _cell,
    _table,
    read_csv,
    read_json,
    read_paste,
    read_upload,
    read_xlsx,
)


XLSX_MAX_UNCOMPRESSED = engine.XLSX_MAX_UNCOMPRESSED
XLSX_MAX_ENTRIES = engine.XLSX_MAX_ENTRIES
PENDING_TTL = 30 * 60  # seconds an anonymous saved contract waits for sign-up
PENDING_MAX_LIVE = 1000
SAVE_FIELD_MAX = 200_000  # characters in the posted contract JSON


from checker_templates import (  # noqa: F401  (re-exported)
    _col,
    TF,
    _violation,
    _shopify_checks,
    _num,
    _journal_checks,
    _full_name_check,
    _mailchimp_checks,
    _WOO_TYPES,
    _woocommerce_checks,
    _xero_checks,
    _parses,
    _qbo_name_check,
    _netsuite_checks,
    _KLAVIYO_CONSENT,
    _klaviyo_checks,
    _square_checks,
    _gusto_checks,
    TEMPLATES,
)
TEMPLATE_VARIANTS = ("full", "required")

# Example contracts (examples.py): fictional recurring files with no
# vendor standard. They share the template shape so the checker,
# save flow, and builder serve both, but they are not vendor
# templates and never take part in template suggestion.
EXAMPLES = _examples.EXAMPLES


from checker_contracts import (  # noqa: E402,F401  (re-exported)
    _entry,
    example_contract,
    template_contract,
    template_required_columns,
)


from checker_suggest import (  # noqa: E402,F401  (re-exported)
    _SUGGESTION_IDENTIFIERS,
    _SUGGESTION_MIN_FILE_COVERAGE,
    _SUGGESTION_MIN_MATCHED,
    suggest_template,
)


# ---- contracts and checks -----------------------------------------------------


from checker_inference import (  # noqa: E402,F401  (re-exported)
    _identity_column,
    apply_suggestions,
    infer_contract,
    suggest_checks,
)


from checker_run_check import run_check  # noqa: E402,F401  (re-exported)


# ---- pending contract ("save as recurring contract") ---------------------------


from checker_sanitize import (  # noqa: E402,F401  (re-exported)
    TEMPLATE_PATTERNS,
    TYPES,
    _CROSS_RULE_KEYS,
    _compact,
    _limit,
    cross_rule_keys,
    sanitize_contract,
    sanitize_cross_rules,
    sanitize_expected_lists,
)

from checker_routes import (  # noqa: E402,F401  (re-exported)
    _DEFAULT_PUBLIC_HOSTS,
    _PUBLIC_HOSTNAME,
    _admit,
    _check_upload,
    _create_dataset,
    _form_page,
    _gate,
    _gate_lock,
    _no_store,
    _public_base_context,
    _public_urls,
    _rate_limited,
    _release,
    accessibility_page,
    api_docs,
    changelog_page,
    check,
    claim_pending_contract,
    example_page,
    example_sample,
    examples_index,
    landing,
    public_base,
    robots,
    save,
    sitemap,
    template_page,
)
