"""Account export and account deletion (track FD store split).

Leaf module: imports dbconn, events, audit, and timeutil only and
never imports store. store re-exports every name here so existing
callers are unchanged. This module is canonical for patching the
export caps: export_account reads them from here, and the webhook
delivery log pruning in store reads WEBHOOK_LOG_KEEP_PER_DATASET
through this module so the cap has one source of truth.
"""

import json

import audit as _audit_module
import dbconn
import events
import timeutil

_audit = _audit_module._audit
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso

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



def _delete_dataset_rows(conn, dataset_id):
    with events.isolated(conn):
        conn.execute(
            "UPDATE measurement_events SET dataset_id=NULL WHERE dataset_id=?",
            (dataset_id,),
        )
    run_ids = "SELECT id FROM runs WHERE dataset_id = ?"
    conn.execute(
        "DELETE FROM ack_snapshot_history"
        " WHERE acknowledgement_id IN"
        " (SELECT id FROM warning_acknowledgements"
        "  WHERE dataset_id = ?)",
        (dataset_id,),
    )
    conn.execute(
        "DELETE FROM ack_matched_history WHERE acknowledgement_id IN"
        " (SELECT id FROM warning_acknowledgements"
        "  WHERE dataset_id = ?)",
        (dataset_id,),
    )
    conn.execute(
        "DELETE FROM ack_refill_slots WHERE dataset_id = ?",
        (dataset_id,),
    )
    conn.execute(f"DELETE FROM violations WHERE run_id IN ({run_ids})", (dataset_id,))
    conn.execute(f"DELETE FROM share_links WHERE run_id IN ({run_ids})", (dataset_id,))
    # Breaker state lives in monitor's table, created lazily;
    # purge the row with the dataset so no orphan pause is
    # left behind (track CJ).
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_circuit'"
    ).fetchone():
        conn.execute(
            "DELETE FROM webhook_circuit WHERE dataset_id = ?",
            (dataset_id,),
        )
    # Exact dropped counters go with the dataset (track CK);
    # guarded like the breaker for pre-counter databases.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_delivery_counters'"
    ).fetchone():
        conn.execute(
            "DELETE FROM webhook_delivery_counters"
            " WHERE dataset_id = ?",
            (dataset_id,),
        )
    for table in (
        "alerts",
        "alert_rules",
        "schedules",
        "runs",
        "contract_versions",
        "dataset_settings",
        "webhook_signing_secrets",
        "webhook_deliveries",
        "ingest_idempotency",
        "dataset_tags",
        "warning_acknowledgements",
        "group_rename_dismissals",
        "group_rename_transitions",
    ):
        conn.execute(f"DELETE FROM {table} WHERE dataset_id = ?", (dataset_id,))
    conn.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))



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



def export_account(db_path, user_id, since=None, until=None,
                   pages=None, dataset_id=None):
    """Everything the account owns, minus credentials, session data, and the
    stored CSV text. Scoped to user_id by construction.

    since/until (ISO timestamps, inclusive) bound every dated list
    and its total; totals always count the range, never rows the
    range excluded. pages maps a list name (see EXPORT_PAGE_SIZES)
    to a 1-based page; page 1 is the newest page and the default,
    so an unparameterized export is unchanged apart from the added
    page and rollup fields. A top-level truncation_summary lists
    every list this file does not fully contain, nested lists
    included, with included vs total."""
    pages = dict(pages or {})
    for name, page in pages.items():
        if name not in EXPORT_PAGE_SIZES:
            raise ValueError(f"Unknown export list: {name}")
        if not isinstance(page, int) or isinstance(page, bool) \
                or page < 1:
            raise ValueError(f"Export page for {name} must be "
                             "a whole number from 1.")

    def page_of(name):
        return pages.get(name, 1)

    def offset_of(name):
        return (page_of(name) - 1) * EXPORT_PAGE_SIZES[name]

    def ranged(column):
        clause, params = "", []
        if since:
            clause += f" AND {column} >= ?"
            params.append(since)
        if until:
            clause += f" AND {column} <= ?"
            params.append(until)
        return clause, params

    with _connect(db_path) as conn:
        # One read snapshot for the whole file: counts, rows, and
        # the rollup agree even while deliveries land.
        conn.execute("BEGIN")
        user = conn.execute(
            "SELECT id, username, created_at, measurement_source, email, email_verified_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if user is None:
            return None
        workspace = conn.execute(
            "SELECT id, name, created_at FROM workspaces WHERE owner_user_id = ?"
            " ORDER BY id LIMIT 1",
            (user_id,),
        ).fetchone()
        # Dataset shells are never date-filtered: a ranged export
        # still names every dataset its dated lists belong to.
        # The range bounds the dated lists inside each dataset.
        dataset_scope = ""
        dataset_params = []
        if dataset_id is not None:
            dataset_scope = " AND id = ?"
            dataset_params = [dataset_id]
        datasets_total = conn.execute(
            "SELECT COUNT(*) FROM datasets WHERE user_id = ?"
            + dataset_scope,
            (user_id, *dataset_params),
        ).fetchone()[0]
        runs_budget = EXPORT_MAX_RUNS_TOTAL
        versions_budget = EXPORT_MAX_VERSIONS_TOTAL
        datasets = []
        for d in conn.execute(
            "SELECT d.id, d.name, d.contract_json, d.created_at, d.workspace_id,"
            " d.pattern_blocked, d.retention_max_runs, d.retention_days,"
            " d.archived_at,"
            " d.last_filename, v.version_no AS current_contract_version_no"
            " FROM datasets d"
            " LEFT JOIN contract_versions v ON v.id = d.current_contract_version_id"
            " WHERE d.user_id = ?"
            + dataset_scope.replace("id =", "d.id =")
            + " ORDER BY d.id LIMIT ? OFFSET ?",
            (user_id, *dataset_params, EXPORT_MAX_DATASETS,
             offset_of("datasets")),
        ).fetchall():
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
                        min(EXPORT_MAX_VERSIONS_PER_DATASET,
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
                     min(EXPORT_MAX_RUNS_PER_DATASET, runs_budget),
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
                     WEBHOOK_LOG_KEEP_PER_DATASET,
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
                     EXPORT_MAX_ACKS_PER_DATASET,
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
                     EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET,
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
                     EXPORT_MAX_REFILL_SLOTS_PER_DATASET,
                     offset_of("acknowledgement_refill_slots")),
                )
            ]
            datasets.append(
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
                    **_export_page_meta(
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
                    **_export_page_meta(
                        "runs", page_of("runs"),
                        len(runs), runs_total),
                    "webhook_deliveries_total": webhook_total,
                    "webhook_deliveries_included": len(
                        webhook_deliveries),
                    "webhook_deliveries_truncated": (
                        webhook_total > len(webhook_deliveries)
                    ),
                    **_export_page_meta(
                        "webhook_deliveries",
                        page_of("webhook_deliveries"),
                        len(webhook_deliveries), webhook_total),
                    "warning_acknowledgements_total": acks_total,
                    "warning_acknowledgements_included": len(
                        acknowledgements),
                    "warning_acknowledgements_truncated": (
                        acks_total > len(acknowledgements)
                    ),
                    **_export_page_meta(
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
                    **_export_page_meta(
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
                    **_export_page_meta(
                        "acknowledgement_refill_slots",
                        page_of("acknowledgement_refill_slots"),
                        len(refill_slots), slots_total),
                }
            )
        # Key metadata only: hashes never leave the database.
        api_keys = [
            dict(row)
            for row in conn.execute(
                "SELECT name, key_prefix, created_at, last_used_at, revoked_at"
                " FROM api_keys WHERE user_id = ? ORDER BY id",
                (user_id,),
            )
        ]
        measurement_events, pilot_record, events_total = events.export(
            conn, user_id, limit=EXPORT_MAX_MEASUREMENT_EVENTS,
            offset=offset_of("measurement_events"),
            since=since, until=until,
        )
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
            (user_id, *au_params, EXPORT_MAX_AUDIT_EVENTS,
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
                     EXPORT_MAX_SUPPORT_MESSAGES,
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
                     EXPORT_MAX_SUPPORT_MESSAGES,
                     offset_of("support_replies")),
                )
            ]
        else:
            reply_total = 0
            support_replies = []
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
                    (user_id, user["username"]),
                )
            ]
            beta_acceptances_status = (
                "recorded" if beta_acceptances
                else "none_recorded")
        else:
            beta_acceptances = []
            beta_acceptances_status = "unavailable"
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
                "page": page_of(name) if name in EXPORT_PAGE_SIZES
                else None,
                "has_more": (
                    total > offset_of(name) + included
                    if name in EXPORT_PAGE_SIZES else False
                ),
                "next_page": (
                    page_of(name) + 1
                    if name in EXPORT_PAGE_SIZES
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
            name: page_of(name) for name in EXPORT_PAGE_SIZES
        },
        "export_page_sizes": dict(EXPORT_PAGE_SIZES),
        "truncation_summary": truncation_summary[:summary_cap],
        "any_truncated": bool(truncation_summary),
        "measurement_events": measurement_events,
        "measurement_events_total": events_total,
        "measurement_events_included": len(measurement_events),
        "measurement_events_truncated": events_total > len(measurement_events),
        **_export_page_meta(
            "measurement_events", page_of("measurement_events"),
            len(measurement_events), events_total),
        "audit_log": audit_log,
        "audit_log_total": audit_total,
        "audit_log_included": len(audit_log),
        "audit_log_truncated": audit_total > len(audit_log),
        **_export_page_meta(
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
        **_export_page_meta(
            "support_messages", page_of("support_messages"),
            len(support_messages), support_total),
        "support_replies": support_replies,
        "support_replies_total": reply_total,
        "support_replies_included": len(support_replies),
        "support_replies_truncated": (
            reply_total > len(support_replies)),
        **_export_page_meta(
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
        **_export_page_meta(
            "datasets", page_of("datasets"),
            len(datasets), datasets_total),
    }



def delete_account(db_path, user_id) -> bool:
    """Remove the user and everything they own in one transaction. Prior
    audit rows keep their IDs but lose the actor link."""
    with _connect(db_path) as conn:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
            return False
        dataset_ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM datasets WHERE user_id = ? OR workspace_id IN"
                " (SELECT id FROM workspaces WHERE owner_user_id = ?)",
                (user_id, user_id),
            )
        ]
        for dataset_id in dataset_ids:
            _delete_dataset_rows(conn, dataset_id)
        # API keys and ingest replays are account-scoped: a deleted
        # account's keys must never authenticate again, even if the
        # numeric user id is later reused.
        conn.execute("DELETE FROM api_keys WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM ingest_idempotency WHERE user_id = ?", (user_id,))
        conn.execute(
            "DELETE FROM builder_create_tokens WHERE user_id = ?",
            (user_id,),
        )
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='create_token_invalid_attempts'"
        ).fetchone():
            conn.execute(
                "DELETE FROM create_token_invalid_attempts"
                " WHERE user_id = ?",
                (user_id,),
            )
        conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
        # Step-up failure rows go with the account (track
        # BY), so a reused numeric id inherits no lock.
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='ops_reauth_failures'"
        ).fetchone():
            conn.execute(
                "DELETE FROM ops_reauth_failures"
                " WHERE user_id = ?",
                (user_id,),
            )
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='support_messages'"
        ).fetchone():
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_replies'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_replies WHERE message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id,),
                )
            # Operator notes are about the account too: they go
            # with it, even though the user never saw them.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_notes'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_notes WHERE message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id,),
                )
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_events'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_events WHERE message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id,),
                )
            # Parked unsent operator drafts go with the
            # conversation, and with the operator account.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_drafts'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_drafts"
                    " WHERE operator_user_id = ?"
                    " OR message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id, user_id),
                )
            conn.execute(
                "DELETE FROM support_messages WHERE user_id = ?", (user_id,)
            )
        conn.execute(
            "DELETE FROM workspace_members WHERE user_id = ? OR workspace_id IN"
            " (SELECT id FROM workspaces WHERE owner_user_id = ?)",
            (user_id, user_id),
        )
        conn.execute("DELETE FROM workspaces WHERE owner_user_id = ?", (user_id,))
        conn.execute(
            "UPDATE audit_log SET actor_user_id = NULL WHERE actor_user_id = ?",
            (user_id,),
        )
        events.anonymize_account(conn, user_id)
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        _audit(
            conn,
            "account_deleted",
            "Account deleted",
            datasets_deleted=len(dataset_ids),
        )
        return True

