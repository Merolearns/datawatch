"""Account export (track FD store split, GY deletion split,
JI section helpers).

Leaf module: imports dbconn, events, and timeutil only and
never imports store. store re-exports every name here so existing
callers are unchanged. Export caps and page metadata live in
export_caps (canonical for patching; export_account reads them
through that module) and are re-exported here. The webhook
delivery log pruning reads WEBHOOK_LOG_KEEP_PER_DATASET from
export_caps, so the cap keeps one source of truth. Account and
dataset deletion live in account_delete and are re-exported here.
Per-dataset, audit, support, beta acceptance, and rollup
sections live in account_export_sections and are re-exported
here; patch them there. The final envelope dict lives in
account_export_envelope and is re-exported here; patch it there.
"""

import dbconn
import events
import timeutil
from account_delete import (  # noqa: F401  (re-exported for existing callers)
    _delete_dataset_rows,
    delete_account,
)
import export_caps
from account_export_envelope import (  # noqa: F401  (re-exported)
    build_export_envelope,
)
from account_export_sections import (  # noqa: F401  (re-exported)
    _export_audit_log,
    _export_beta_acceptances,
    _export_dataset,
    _export_support,
    _truncation_summary,
)
from export_caps import (  # noqa: F401  (re-exported for existing callers)
    EXPORT_MAX_ACKS_PER_DATASET,
    EXPORT_MAX_AUDIT_EVENTS,
    EXPORT_MAX_DATASETS,
    EXPORT_MAX_MEASUREMENT_EVENTS,
    EXPORT_MAX_REFILL_SLOTS_PER_DATASET,
    EXPORT_MAX_RUNS_PER_DATASET,
    EXPORT_MAX_RUNS_TOTAL,
    EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET,
    EXPORT_MAX_SUPPORT_MESSAGES,
    EXPORT_MAX_VERSIONS_PER_DATASET,
    EXPORT_MAX_VERSIONS_TOTAL,
    EXPORT_PAGE_SIZES,
    WEBHOOK_LOG_KEEP_PER_DATASET,
    _export_page_meta,
)

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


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
        if name not in export_caps.EXPORT_PAGE_SIZES:
            raise ValueError(f"Unknown export list: {name}")
        if not isinstance(page, int) or isinstance(page, bool) \
                or page < 1:
            raise ValueError(f"Export page for {name} must be "
                             "a whole number from 1.")

    def page_of(name):
        return pages.get(name, 1)

    def offset_of(name):
        return (page_of(name) - 1) * export_caps.EXPORT_PAGE_SIZES[name]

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
        runs_budget = export_caps.EXPORT_MAX_RUNS_TOTAL
        versions_budget = export_caps.EXPORT_MAX_VERSIONS_TOTAL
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
            (user_id, *dataset_params, export_caps.EXPORT_MAX_DATASETS,
             offset_of("datasets")),
        ).fetchall():
            entry, runs_budget, versions_budget = (
                _export_dataset(
                    conn, d, ranged, page_of, offset_of,
                    runs_budget, versions_budget))
            datasets.append(entry)
            # Preserved quirk: the loop variable reused the
            # dataset_id parameter, so the returned
            # export_dataset_id is the last included dataset
            # id when any dataset is included.
            dataset_id = entry["id"]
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
            conn, user_id, limit=export_caps.EXPORT_MAX_MEASUREMENT_EVENTS,
            offset=offset_of("measurement_events"),
            since=since, until=until,
        )
        audit_log, audit_total = _export_audit_log(
            conn, user_id, ranged, offset_of)
        (support_messages, support_total, support_replies,
         reply_total) = _export_support(
            conn, user_id, ranged, offset_of)
        beta_acceptances, beta_acceptances_status = (
            _export_beta_acceptances(
                conn, user_id, user["username"]))
    truncation_summary = _truncation_summary(
        datasets, datasets_total, measurement_events,
        events_total, audit_log, audit_total, support_messages,
        support_total, support_replies, reply_total, page_of,
        offset_of)
    # dataset_id here carries the preserved quirk noted in the
    # loop above: the last included dataset id, or the original
    # parameter when no dataset was included. Do not "fix" it.
    return build_export_envelope(
        dataset_id=dataset_id,
        truncation_summary=truncation_summary, since=since,
        until=until, page_of=page_of,
        measurement_events=measurement_events,
        events_total=events_total, audit_log=audit_log,
        audit_total=audit_total, support_messages=support_messages,
        support_total=support_total, support_replies=support_replies,
        reply_total=reply_total, beta_acceptances=beta_acceptances,
        beta_acceptances_status=beta_acceptances_status,
        pilot_record=pilot_record, user=user, workspace=workspace,
        api_keys=api_keys, datasets=datasets,
        datasets_total=datasets_total)
