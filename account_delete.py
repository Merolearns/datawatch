"""Account and dataset deletion (track GY account export split).

Leaf module: imports audit, dbconn, and events only and never
imports account_export or store. account_export re-exports both
names so existing callers are unchanged. This module is the
patch target for the deletion functions.
"""

import audit as _audit_module
import dbconn
import events

_audit = _audit_module._audit
_connect = dbconn.connect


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
