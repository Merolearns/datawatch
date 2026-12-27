"""Measurement event schema, buckets, and property sanitizing (track GL).

Extracted verbatim from events.py: the stage/source lists, bucket and
enum definitions, the event schema, and the pure helpers that bucket
values and sanitize properties before recording. events re-exports
every name here so existing callers are unchanged. This module is
canonical for patching the moved names; it never imports events.
No client data belongs in this module.

Track VG: the bucket helpers (bucket and its seven named wrappers)
moved into events_buckets, which reads the BUCKETS and ENUMS tables
here through this module at call time; this module re-exports the
helpers by import binding, so patch events_buckets for their bodies
and patch the tables here to govern them.

Track VJ: slug and the sanitize body moved into events_sanitize,
which reads the SCHEMA and ENUMS tables and the slug validator here
through this module at call time. slug is re-exported by import
binding; sanitize keeps a thin wrapper under its original name
because a track VG pin holds its module home here, and the wrapper
delegates to the leaf body through the leaf module object. Callers
that bound sanitize here (events, events_record) therefore hold the
wrapper, not the leaf function; it delegates on every call, so their
behavior is unchanged. Patch events_sanitize for the sanitize body;
patching sanitize here replaces only the wrapper.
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



from events_buckets import (  # noqa: F401  (re-exported)
    amount_bucket,
    bucket,
    columns_bucket,
    days_bucket,
    delivery_bucket,
    rows_bucket,
    score_bucket,
    violations_bucket,
)

import events_sanitize as _events_sanitize_module
from events_sanitize import slug  # noqa: F401  (re-exported)


def sanitize(event_type, properties):
    return _events_sanitize_module.sanitize(event_type, properties)


def anon_hash(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else None

