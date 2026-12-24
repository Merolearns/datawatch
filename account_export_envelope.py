"""Account export envelope assembly (track QV account_export split).

Leaf module: the final result dict of export_account, built from
the already-computed sections. The truncation summary is capped
here (newest 1000 entries kept, the omitted count reported), and
every top-level count, total, truncation flag, and page metadata
entry is derived from the section values passed in, so the shape
stays exactly the one export_account has always returned.
export_account resolves this function through its own module
globals at call time, so patching
account_export.build_export_envelope intercepts the export path;
patching this leaf governs direct leaf callers. This module
imports export_caps and timeutil only and never imports
account_export (the caps stay canonical in export_caps, read at
call time through that module, exactly as before).
"""

import export_caps
import timeutil

_utc_now = timeutil.utc_now_iso


def build_export_envelope(dataset_id, truncation_summary, since,
                          until, page_of, measurement_events,
                          events_total, audit_log, audit_total,
                          support_messages, support_total,
                          support_replies, reply_total,
                          beta_acceptances, beta_acceptances_status,
                          pilot_record, user, workspace, api_keys,
                          datasets, datasets_total):
    summary_cap = 1000
    summary_omitted = max(
        0, len(truncation_summary) - summary_cap)
    return {
        "export_schema_version": 5,
        "export_dataset_id": dataset_id,
        "truncation_summary_scope": (
            "Lists inside the datasets and runs included in "
            "this file, plus the top-level lists. A dataset or "
            "run left out by paging is named by its parent "
            "list entry, not by each nested list. Totals count "
            "the requested date range only."
        ),
        "truncation_summary_truncated": bool(summary_omitted),
        "truncation_summary_omitted": summary_omitted,
        "export_range": {"since": since, "until": until},
        "export_pages": {
            name: page_of(name) for name in export_caps.EXPORT_PAGE_SIZES
        },
        "export_page_sizes": dict(export_caps.EXPORT_PAGE_SIZES),
        "truncation_summary": truncation_summary[:summary_cap],
        "any_truncated": bool(truncation_summary),
        "measurement_events": measurement_events,
        "measurement_events_total": events_total,
        "measurement_events_included": len(measurement_events),
        "measurement_events_truncated": events_total > len(measurement_events),
        **export_caps._export_page_meta(
            "measurement_events", page_of("measurement_events"),
            len(measurement_events), events_total),
        "audit_log": audit_log,
        "audit_log_total": audit_total,
        "audit_log_included": len(audit_log),
        "audit_log_truncated": audit_total > len(audit_log),
        **export_caps._export_page_meta(
            "audit_log", page_of("audit_log"),
            len(audit_log), audit_total),
        "audit_log_included_range": (
            {
                "oldest_included_at": audit_log[-1]["created_at"],
                "newest_included_at": audit_log[0]["created_at"],
            }
            if audit_log else None
        ),
        "support_messages": support_messages,
        "support_messages_total": support_total,
        "support_messages_included": len(support_messages),
        "support_messages_truncated": (
            support_total > len(support_messages)),
        **export_caps._export_page_meta(
            "support_messages", page_of("support_messages"),
            len(support_messages), support_total),
        "support_replies": support_replies,
        "support_replies_total": reply_total,
        "support_replies_included": len(support_replies),
        "support_replies_truncated": (
            reply_total > len(support_replies)),
        **export_caps._export_page_meta(
            "support_replies", page_of("support_replies"),
            len(support_replies), reply_total),
        "beta_acceptances": beta_acceptances,
        "beta_acceptances_status": beta_acceptances_status,
        "beta_acceptances_note": (
            "Acceptance version, time, method, and terms "
            "hash only. Hashed client address and hashed "
            "browser string recorded at acceptance are "
            "excluded from this export."),
        "pilot_record": pilot_record,
        "exported_at": _utc_now(),
        "account": dict(user),
        "workspace": dict(workspace) if workspace else None,
        "api_keys": api_keys,
        "datasets": datasets,
        "datasets_total": datasets_total,
        "datasets_included": len(datasets),
        "datasets_truncated": datasets_total > len(datasets),
        **export_caps._export_page_meta(
            "datasets", page_of("datasets"),
            len(datasets), datasets_total),
    }
