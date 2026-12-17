"""Account export caps and page metadata (track HM split).

Leaf module: imports nothing and never imports account_export or
store. This module is canonical for patching the export caps:
export_account reads them through this module so one knob governs
every list, and account_export/store re-export every name here so
existing callers are unchanged. EXPORT_PAGE_SIZES values are the
cap values at import time, as before.
"""

# Newest webhook delivery log rows kept per dataset; also the
# export page size for webhook deliveries.
WEBHOOK_LOG_KEEP_PER_DATASET = 50

# Account export caps: newest rows first, with totals and truncation
# markers in the export so a capped export never looks complete.
EXPORT_MAX_DATASETS = 500
EXPORT_MAX_RUNS_PER_DATASET = 1_000
EXPORT_MAX_VERSIONS_PER_DATASET = 200
EXPORT_MAX_MEASUREMENT_EVENTS = 10_000
# Global budgets across datasets, so a grandfathered account with many
# datasets cannot produce an unbounded in-memory export.
EXPORT_MAX_RUNS_TOTAL = 10_000
EXPORT_MAX_VERSIONS_TOTAL = 2_000
EXPORT_MAX_ACKS_PER_DATASET = 100
EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET = 500
EXPORT_MAX_AUDIT_EVENTS = 1_000
EXPORT_MAX_SUPPORT_MESSAGES = 500
EXPORT_MAX_REFILL_SLOTS_PER_DATASET = 500
# Per-list page sizes for the account export. Every capped list can
# be paged with its own page parameter (page 1 is the newest page,
# the historical default) and bounded by an optional date range, so
# a truncated list is retrievable in full across pages instead of
# being a dead end. Ordering is stable (newest first, id tiebreak)
# so pages never overlap or skip rows between downloads.
EXPORT_PAGE_SIZES = {
    "datasets": EXPORT_MAX_DATASETS,
    "contract_versions": EXPORT_MAX_VERSIONS_PER_DATASET,
    "runs": EXPORT_MAX_RUNS_PER_DATASET,
    "webhook_deliveries":
        WEBHOOK_LOG_KEEP_PER_DATASET,
    "warning_acknowledgements": EXPORT_MAX_ACKS_PER_DATASET,
    "acknowledgement_snapshot_history": (
        EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET
    ),
    "acknowledgement_refill_slots": (
        EXPORT_MAX_REFILL_SLOTS_PER_DATASET
    ),
    "measurement_events": EXPORT_MAX_MEASUREMENT_EVENTS,
    "audit_log": EXPORT_MAX_AUDIT_EVENTS,
    "support_messages": EXPORT_MAX_SUPPORT_MESSAGES,
    "support_replies": EXPORT_MAX_SUPPORT_MESSAGES,
}






def _export_page_meta(name, page, included, total):
    """Page fields for one capped export list. has_more means a
    later page holds rows this file does not; truncated means this
    file alone does not contain the whole list."""
    size = EXPORT_PAGE_SIZES[name]
    return {
        f"{name}_page": page,
        f"{name}_page_size": size,
        f"{name}_has_more": total > (page - 1) * size + included,
    }


