"""Measurement event schema, buckets, and property sanitizing (track GL).

Extracted verbatim from events.py: the stage/source lists, bucket and
enum definitions, the event schema, and the pure helpers that bucket
values and sanitize properties before recording. events re-exports
every name here so existing callers are unchanged. This module is
canonical for patching the moved names; it never imports events.
No client data belongs in this module.
"""

import hashlib

STAGES = ("recruited", "activated", "repeat", "forwarded", "priced", "paid", "churned")
SOURCES = ("organic", "pilot")
BUCKETS = {
    "row_bucket": ("0", "1", "2-10", "11-100", "101-1000", "1001-10000", "10001+"),
    "violation_bucket": ("0", "1", "2-10", "11-100", "101-1000", "1001+"),
    "score_bucket": ("0-49", "50-79", "80-89", "90-94", "95-99", "100"),
    "delivery_index_bucket": ("0", "1", "2", "3", "4-5", "6-10", "11+"),
    "amount_bucket": ("0", "1-999", "1000-4999", "5000-9999", "10000-24999", "25000+"),
    "days_from_first_bucket": ("0", "1", "2-7", "8-30", "31-90", "91+"),
}
ENUMS = {
    **BUCKETS,
    "page": ("landing", "checker", "template", "example"),
    "referrer_class": ("direct", "internal", "search", "social", "other"),
    "file_type": ("csv", "xlsx", "json", "ndjson", "unknown"),
    "failure_class": (
        "too_large",
        "row_cap",
        "parse_error",
        "rate_limited",
        "busy",
        "missing_file",
        "other",
    ),
    "kind": ("clean", "bad", "violations"),
    "signup_source": ("checker_save", "direct", "template_page", "example_page", "unknown"),
    "origin": ("template", "example", "inferred", "manual", "clone", "checker_save", "unknown"),
    "template_variant": ("full", "required"),
    "contract_count_bucket": ("1", "2", "3", "4-5", "6-10", "11+"),
    "column_count_bucket": ("1", "2-5", "6-10", "11-25", "26-50", "51-100"),
    "run_source": ("manual", "scheduled", "api", "fetch", "other"),
    "expiry_days": ("1", "7", "30", "90", "other"),
    "open_kind": ("first", "repeat"),
    "viewer_kind": ("owner", "non_owner", "unknown"),
    "rule_kind": (
        "score_below",
        "errors_above",
        "row_count_change",
        "freshness_missed",
        "other",
    ),
    "stage": STAGES,
    "response": ("stated", "no", "maybe"),
}
SCHEMA = {
    "checker_page_view": ("page", "template_slug", "referrer_class", "utm_source"),
    "checker_run_completed": (
        "template_slug",
        "file_type",
        "row_bucket",
        "violation_bucket",
        "score_bucket",
    ),
    "checker_run_failed": ("template_slug", "failure_class"),
    "checker_download": ("kind", "template_slug"),
    "checker_template_suggested": ("template_slug",),
    "signup_completed": ("signup_source", "template_slug"),
    "contract_saved": (
        "is_first_contract",
        "origin",
        "template_slug",
        "template_variant",
        "contract_count_bucket",
    ),
    "second_contract_created": (
        "origin",
        "template_slug",
        "template_variant",
        "days_from_first_bucket",
    ),
    "contract_draft_inferred": (
        "file_type",
        "row_bucket",
        "column_count_bucket",
    ),
    "sample_dataset_created": (
        "row_bucket",
        "violation_bucket",
        "score_bucket",
    ),
    "contract_run": (
        "run_source",
        "delivery_index_bucket",
        "row_bucket",
        "violation_bucket",
        "score_bucket",
    ),
    "contract_repeat_3": ("days_from_first_bucket",),
    "share_link_created": ("expiry_days",),
    "share_link_opened": ("open_kind", "viewer_kind"),
    "alert_fired": ("rule_kind",),
    "pilot_stage_changed": ("stage",),
    "price_stated": ("response", "amount_bucket"),
    "paid_pilot_started": ("amount_bucket",),
}



def bucket(value, bounds, labels):
    for bound, label in zip(bounds, labels):
        if value <= bound:
            return label
    return labels[-1]


def rows_bucket(n):
    return bucket(n, [0, 1, 10, 100, 1000, 10000], BUCKETS["row_bucket"])


def violations_bucket(n):
    return bucket(n, [0, 1, 10, 100, 1000], BUCKETS["violation_bucket"])


def score_bucket(n):
    for edge, label in zip((50, 80, 90, 95, 100), BUCKETS["score_bucket"]):
        if n < edge:
            return label
    return "100"


def delivery_bucket(n):
    return bucket(n, [0, 1, 2, 3, 5, 10], BUCKETS["delivery_index_bucket"])


def columns_bucket(n):
    return bucket(
        n,
        [1, 5, 10, 25, 50],
        ENUMS["column_count_bucket"],
    )


def amount_bucket(cents):
    return bucket(cents, [0, 999, 4999, 9999, 24999], BUCKETS["amount_bucket"])


def days_bucket(n):
    return bucket(n, [0, 1, 7, 30, 90], BUCKETS["days_from_first_bucket"])


def slug(value):
    # Only product-defined slugs are accepted, never arbitrary client strings.
    import checker

    return (
        value
        if value in checker.TEMPLATES
        or value in checker.EXAMPLES
        or value in ("inferred", "unknown")
        else None
    )


def sanitize(event_type, properties):
    if event_type not in SCHEMA:
        raise ValueError("Unknown measurement event")
    clean = {}
    for key, value in properties.items():
        if key not in SCHEMA[event_type]:
            continue
        if value is None:
            clean[key] = None
        elif key == "is_first_contract" and type(value) is bool:
            clean[key] = value
        elif key == "template_slug" and isinstance(value, str) and slug(value):
            clean[key] = value
        elif (
            key == "utm_source"
            and isinstance(value, str)
            and value
            in (
                "google",
                "bing",
                "duckduckgo",
                "linkedin",
                "facebook",
                "twitter",
                "x",
                "reddit",
                "newsletter",
                "pilot",
                "organic",
            )
        ):
            clean[key] = value
        elif key in ENUMS and type(value) is str and value in ENUMS[key]:
            clean[key] = value
    return clean


def anon_hash(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else None

