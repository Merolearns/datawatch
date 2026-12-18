"""Account export section helpers (track JI).

Leaf module: imports json and export_caps only and never imports
account_export or store. account_export re-exports every name
here so existing callers are unchanged; patch these helpers
here, not through account_export. Caps are read through
export_caps, which stays canonical for patching.
"""

import json

import export_caps


def _export_dataset(conn, d, ranged, page_of, offset_of,
                    runs_budget, versions_budget):
    """One dataset entry with its dated lists; returns the entry
    and the remaining runs and versions budgets."""
    dataset_id = d["id"]
    v_clause, v_params = ranged("created_at")
    versions_total = conn.execute(
        "SELECT COUNT(*) FROM contract_versions"
        " WHERE dataset_id = ?" + v_clause,
        (dataset_id, *v_params),
    ).fetchone()[0]
    versions = [
        {
            "version_no": v["version_no"],
            "created_at": v["created_at"],
            "change_summary": v["change_summary"],
            "contract": json.loads(v["contract_json"]),
        }
        for v in conn.execute(
            "SELECT version_no, created_at, change_summary, contract_json"
            " FROM contract_versions WHERE dataset_id = ?"
            + v_clause
            + " ORDER BY version_no DESC, id DESC"
            " LIMIT ? OFFSET ?",
            (
                dataset_id, *v_params,
                min(export_caps.EXPORT_MAX_VERSIONS_PER_DATASET,
                    versions_budget),
                offset_of("contract_versions"),
            ),
        )
    ][::-1]
    versions_budget -= len(versions)
    schedule = conn.execute(
        "SELECT interval_minutes, enabled, last_run_at, next_run_at"
        " FROM schedules WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()
    rules = conn.execute(
        "SELECT score_below, errors_above, warnings_above FROM alert_rules WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()
    settings = conn.execute(
        "SELECT source_url, source_header_name, source_header_host,"
        " webhook_url, freshness_time,"
        " freshness_utc_offset_minutes, row_count_change_pct, email_alerts,"
        " expected_interval_days"
        " FROM dataset_settings WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()
    r_clause, r_params = ranged("created_at")
    runs_total = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE dataset_id = ?"
        + r_clause,
        (dataset_id, *r_params),
    ).fetchone()[0]
    runs = [
        dict(r)
        for r in conn.execute(
            "SELECT r.id, r.filename, r.score, r.errors, r.warnings,"
            " r.acknowledged_warnings,"
            " r.total_rows, r.checks_run, r.source, r.created_at,"
            " r.duplicate_of_run_id,"
            " r.violation_metadata_json,"
            " (SELECT COUNT(*) FROM violations"
            "  WHERE run_id = r.id)"
            "  AS violations_included,"
            " v.version_no AS contract_version_no"
            " FROM runs r"
            " LEFT JOIN contract_versions v ON v.id = r.contract_version_id"
            " WHERE r.dataset_id = ?"
            + r_clause.replace("created_at", "r.created_at")
            + " ORDER BY r.created_at DESC, r.id DESC"
            " LIMIT ? OFFSET ?",
            (dataset_id, *r_params,
             min(export_caps.EXPORT_MAX_RUNS_PER_DATASET, runs_budget),
             offset_of("runs")),
        )
    ][::-1]
    runs_budget -= len(runs)
    for run in runs:
        metadata = json.loads(
            run.pop("violation_metadata_json") or "{}"
        )
        run["violations_total"] = metadata.get(
            "violations_total",
            run["violations_included"],
        )
        run["violations_truncated"] = bool(
            metadata.get("violations_truncated")
        ) or (
            run["violations_total"]
            > run["violations_included"]
        )
    # Every capped list carries included vs total, so
    # a capped export never looks complete.
    w_clause, w_params = ranged("created_at")
    webhook_total = conn.execute(
        "SELECT COUNT(*) FROM webhook_deliveries"
        " WHERE dataset_id = ?" + w_clause,
        (dataset_id, *w_params),
    ).fetchone()[0]
    webhook_deliveries = [
        dict(row)
        for row in conn.execute(
            "SELECT alert_id, is_test, is_probe, outcome,"
            " http_status, error_type, attempts, created_at"
            " FROM webhook_deliveries WHERE dataset_id = ?"
            + w_clause
            + " ORDER BY id DESC LIMIT ? OFFSET ?",
            (dataset_id, *w_params,
             export_caps.WEBHOOK_LOG_KEEP_PER_DATASET,
             offset_of("webhook_deliveries")),
        )
    ]
    a_clause, a_params = ranged("created_at")
    acks_total = conn.execute(
        "SELECT COUNT(*) FROM warning_acknowledgements"
        " WHERE dataset_id = ?" + a_clause,
        (dataset_id, *a_params),
    ).fetchone()[0]
    acknowledgements = [
        dict(row)
        for row in conn.execute(
            "SELECT id, column_name, rule, value, note,"
            " scope, expires_at, consumed_at,"
            " consumed_run_id, revoked_at, created_at,"
            " observed_count, ceiling, group_value,"
            " observed_deviation, deviation_bound,"
            " deviation_bounds_by_group,"
            " materiality_percent, backfilled_at,"
            " backfill_provisional_until,"
            " backfill_confirmed_at,"
            " backfill_declined_at,"
            " review_deadline_at, review_snoozed_at,"
            " review_snooze_reason,"
            " provisional_basis, review_basis,"
            " last_refill_at"
            " FROM warning_acknowledgements"
            " WHERE dataset_id = ?" + a_clause
            + " ORDER BY id DESC LIMIT ? OFFSET ?",
            (dataset_id, *a_params,
             export_caps.EXPORT_MAX_ACKS_PER_DATASET,
             offset_of("warning_acknowledgements")),
        )
    ]
    h_clause, h_params = ranged("h.created_at")
    history_total = conn.execute(
        "SELECT COUNT(*) FROM ack_snapshot_history h"
        " JOIN warning_acknowledgements a"
        "  ON a.id = h.acknowledgement_id"
        " WHERE a.dataset_id = ?" + h_clause,
        (dataset_id, *h_params),
    ).fetchone()[0]
    snapshot_history = [
        dict(row)
        for row in conn.execute(
            "SELECT h.acknowledgement_id,"
            " h.kind, h.event, h.basis_json,"
            " h.window_days, h.operative_date,"
            " h.created_at"
            " FROM ack_snapshot_history h"
            " JOIN warning_acknowledgements a"
            "  ON a.id = h.acknowledgement_id"
            " WHERE a.dataset_id = ?" + h_clause
            + " ORDER BY h.id DESC LIMIT ? OFFSET ?",
            (dataset_id, *h_params,
             export_caps.EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET,
             offset_of(
                 "acknowledgement_snapshot_history")),
        )
    ]
    s_clause, s_params = ranged("updated_at")
    slots_total = conn.execute(
        "SELECT COUNT(*) FROM ack_refill_slots"
        " WHERE dataset_id = ?" + s_clause,
        (dataset_id, *s_params),
    ).fetchone()[0]
    refill_slots = [
        dict(row)
        for row in conn.execute(
            "SELECT column_name, rule,"
            " queue_time, updated_at"
            " FROM ack_refill_slots"
            " WHERE dataset_id = ?" + s_clause
            + " ORDER BY column_name, rule"
            " LIMIT ? OFFSET ?",
            (dataset_id, *s_params,
             export_caps.EXPORT_MAX_REFILL_SLOTS_PER_DATASET,
             offset_of("acknowledgement_refill_slots")),
        )
    ]
    entry = (
        {
            "id": dataset_id,
            "name": d["name"],
            "created_at": d["created_at"],
            "workspace_id": d["workspace_id"],
            "pattern_blocked": bool(d["pattern_blocked"]),
            "archived_at": d["archived_at"],
            "current_contract_version_no": d["current_contract_version_no"],
            "contract": json.loads(d["contract_json"]),
            "contract_versions": versions,
            "contract_versions_total": versions_total,
            "contract_versions_included": len(versions),
            "contract_versions_truncated": versions_total > len(versions),
            **export_caps._export_page_meta(
                "contract_versions",
                page_of("contract_versions"),
                len(versions), versions_total),
            "retention": {
                "max_runs": d["retention_max_runs"],
                "days": d["retention_days"],
            },
            "last_filename": d["last_filename"],
            "tags": [
                row[0]
                for row in conn.execute(
                    "SELECT tag FROM dataset_tags"
                    " WHERE dataset_id = ? ORDER BY tag",
                    (dataset_id,),
                )
            ],
            "schedule": dict(schedule) if schedule else None,
            "alert_rules": dict(rules) if rules else None,
            "recurring_settings": dict(settings) if settings else None,
            # Delivery outcomes only; the log stores no URL or payload.
            "webhook_deliveries": webhook_deliveries,
            "warning_acknowledgements": acknowledgements,
            # Append-only cadence snapshot history:
            # basis, window, dates, event. No
            # acknowledged values or group names.
            "acknowledgement_snapshot_history": (
                snapshot_history
            ),
            "runs": runs,
            "runs_total": runs_total,
            "runs_included": len(runs),
            "runs_truncated": runs_total > len(runs),
            **export_caps._export_page_meta(
                "runs", page_of("runs"),
                len(runs), runs_total),
            "webhook_deliveries_total": webhook_total,
            "webhook_deliveries_included": len(
                webhook_deliveries),
            "webhook_deliveries_truncated": (
                webhook_total > len(webhook_deliveries)
            ),
            **export_caps._export_page_meta(
                "webhook_deliveries",
                page_of("webhook_deliveries"),
                len(webhook_deliveries), webhook_total),
            "warning_acknowledgements_total": acks_total,
            "warning_acknowledgements_included": len(
                acknowledgements),
            "warning_acknowledgements_truncated": (
                acks_total > len(acknowledgements)
            ),
            **export_caps._export_page_meta(
                "warning_acknowledgements",
                page_of("warning_acknowledgements"),
                len(acknowledgements), acks_total),
            "acknowledgement_snapshot_history_total": (
                history_total
            ),
            "acknowledgement_snapshot_history_included": len(
                snapshot_history),
            "acknowledgement_snapshot_history_truncated": (
                history_total > len(snapshot_history)
            ),
            **export_caps._export_page_meta(
                "acknowledgement_snapshot_history",
                page_of(
                    "acknowledgement_snapshot_history"),
                len(snapshot_history), history_total),
            "acknowledgement_refill_slots": refill_slots,
            "acknowledgement_refill_slots_total": (
                slots_total
            ),
            "acknowledgement_refill_slots_included": len(
                refill_slots),
            "acknowledgement_refill_slots_truncated": (
                slots_total > len(refill_slots)
            ),
            **export_caps._export_page_meta(
                "acknowledgement_refill_slots",
                page_of("acknowledgement_refill_slots"),
                len(refill_slots), slots_total),
        }
    )
    return entry, runs_budget, versions_budget


def _export_audit_log(conn, user_id, ranged, offset_of):
    """Audit entries with numeric metadata only, plus total."""
    au_clause, au_params = ranged("created_at")
    audit_total = conn.execute(
        "SELECT COUNT(*) FROM audit_log"
        " WHERE actor_user_id = ?" + au_clause,
        (user_id, *au_params),
    ).fetchone()[0]
    audit_log = []
    for row in conn.execute(
        "SELECT id, workspace_id, dataset_id, event_type,"
        " summary, metadata_json, created_at"
        " FROM audit_log WHERE actor_user_id = ?"
        + au_clause
        + " ORDER BY id DESC LIMIT ? OFFSET ?",
        (user_id, *au_params, export_caps.EXPORT_MAX_AUDIT_EVENTS,
         offset_of("audit_log")),
    ):
        entry = dict(row)
        metadata = json.loads(entry.pop("metadata_json"))
        entry["metadata"] = {
            key: value
            for key, value in metadata.items()
            if isinstance(value, (int, float, bool))
            or value is None
        }
        audit_log.append(entry)
    # Support messages are the owner's own words; export them
    return audit_log, audit_total


def _export_support(conn, user_id, ranged, offset_of):
    """Support messages and replies with totals; lazy tables
    export honest zeros."""
    # with the same cap, paging, and range rules as other lists.
    # The table is created lazily by pilot.py, so a database
    # that never saw the support page exports an honest zero.
    sup_clause, sup_params = ranged("created_at")
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='support_messages'"
    ).fetchone():
        support_total = conn.execute(
            "SELECT COUNT(*) FROM support_messages"
            " WHERE user_id = ?" + sup_clause,
            (user_id, *sup_params),
        ).fetchone()[0]
        support_messages = [
            dict(row)
            for row in conn.execute(
                "SELECT subject, body, created_at, handled_at, closed_at"
                " FROM support_messages WHERE user_id = ?"
                + sup_clause
                + " ORDER BY id DESC LIMIT ? OFFSET ?",
                (user_id, *sup_params,
                 export_caps.EXPORT_MAX_SUPPORT_MESSAGES,
                 offset_of("support_messages")),
            )
        ]
    else:
        support_total = 0
        support_messages = []
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='support_replies'"
    ).fetchone():
        reply_total = conn.execute(
            "SELECT COUNT(*) FROM support_replies r"
            " JOIN support_messages m ON m.id = r.message_id"
            " WHERE m.user_id = ?" + sup_clause.replace(
                "created_at", "r.created_at"),
            (user_id, *sup_params),
        ).fetchone()[0]
        support_replies = [
            dict(row)
            for row in conn.execute(
                "SELECT m.subject AS message_subject, r.author,"
                " r.body, r.created_at, r.final, r.was_final"
                " FROM support_replies r"
                " JOIN support_messages m ON m.id = r.message_id"
                " WHERE m.user_id = ?"
                + sup_clause.replace("created_at", "r.created_at")
                + " ORDER BY r.id DESC LIMIT ? OFFSET ?",
                (user_id, *sup_params,
                 export_caps.EXPORT_MAX_SUPPORT_MESSAGES,
                 offset_of("support_replies")),
            )
        ]
    else:
        reply_total = 0
        support_replies = []
    return (support_messages, support_total,
            support_replies, reply_total)


def _export_beta_acceptances(conn, user_id, username):
    """Beta acceptance receipt fields and status."""
    # Beta acceptance receipt (track DS): disclosed fields
    # only, never IP or user-agent hashes. Username-bound
    # so a reused account id exports nothing of the old
    # account. Table is lazy (pilot.py); absence is zero.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='beta_acceptances'"
    ).fetchone():
        beta_acceptances = [
            {
                "version": row["version"],
                "accepted_at": row["accepted_at"],
                "method": row["method"],
                "terms_hash": row["terms_hash"],
            }
            for row in conn.execute(
                "SELECT version, accepted_at, method,"
                " terms_hash FROM beta_acceptances"
                " WHERE user_id = ? AND username = ?"
                " ORDER BY version",
                (user_id, username),
            )
        ]
        beta_acceptances_status = (
            "recorded" if beta_acceptances
            else "none_recorded")
    else:
        beta_acceptances = []
        beta_acceptances_status = "unavailable"
    return beta_acceptances, beta_acceptances_status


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
