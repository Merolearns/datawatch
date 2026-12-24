"""Public front door: landing page, free anonymous checker, template pages.

Uploaded rows are never stored: the file is parsed and validated in memory,
and the downloads are built in the browser from the result page. Only when a
visitor chooses "save as recurring contract" is the contract (column names
and rules, no rows) stored, briefly, until they sign in or sign up.
"""

import os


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
