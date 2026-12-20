"""Account export truncation rollup (track MY).

Leaf module: imports export_caps only and never imports
account_export_sections, account_export, or store.
account_export_sections re-exports _truncation_summary so
existing callers are unchanged; patch the rollup here, not
through account_export_sections. Page sizes are read through
export_caps, which stays canonical for patching.
"""

import export_caps


def _truncation_summary(datasets, datasets_total,
                        measurement_events, events_total,
                        audit_log, audit_total,
                        support_messages, support_total,
                        support_replies, reply_total,
                        page_of, offset_of):
    # Rollup: every list this file does not fully contain, nested
    # lists included, so completeness can be judged at the top
    # level without walking every dataset. A paged list counts as
    # truncated in any single file; has_more and the page fields
    # say how to retrieve the rest.
    truncation_summary = []

    def _rollup(name, included, total, dataset=None, run_id=None):
        if total > included:
            entry = {
                "list": name,
                "included": included,
                "total": total,
                "page": page_of(name) if name in export_caps.EXPORT_PAGE_SIZES
                else None,
                "has_more": (
                    total > offset_of(name) + included
                    if name in export_caps.EXPORT_PAGE_SIZES else False
                ),
                "next_page": (
                    page_of(name) + 1
                    if name in export_caps.EXPORT_PAGE_SIZES
                    and total > offset_of(name) + included
                    else None
                ),
            }
            if dataset is not None:
                entry["dataset_id"] = dataset["id"]
                entry["dataset_name"] = dataset["name"]
            if run_id is not None:
                entry["run_id"] = run_id
            truncation_summary.append(entry)

    _rollup("datasets", len(datasets), datasets_total)
    _rollup("measurement_events", len(measurement_events),
            events_total)
    _rollup("audit_log", len(audit_log), audit_total)
    _rollup("support_messages", len(support_messages), support_total)
    _rollup("support_replies", len(support_replies), reply_total)
    for dataset in datasets:
        for name in (
            "contract_versions", "runs", "webhook_deliveries",
            "warning_acknowledgements",
            "acknowledgement_snapshot_history",
            "acknowledgement_refill_slots",
        ):
            _rollup(name, dataset[f"{name}_included"],
                    dataset[f"{name}_total"], dataset=dataset)
        for run in dataset["runs"]:
            _rollup("run_violations",
                    run["violations_included"],
                    run["violations_total"],
                    dataset=dataset, run_id=run["id"])
    return truncation_summary
