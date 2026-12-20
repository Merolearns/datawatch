"""Account export user-level section helpers (track MQ).

Leaf module: imports json and export_caps only and never imports
account_export_sections, account_export, or store.
account_export_sections re-exports every name here so existing
callers are unchanged; patch these helpers here, not through
account_export_sections. Caps are read through export_caps,
which stays canonical for patching.
"""

import json

import export_caps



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
