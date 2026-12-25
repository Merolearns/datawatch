"""Alert email claims: the one-shot send claim and the target lookup.

Extracted from email_tokens.py (track RT); email_tokens re-exports
every name here so existing callers (webhook_email_tags and store
included) are unchanged, and identity holds at every hop. This
module is canonical for patching the functions below; rebinding
email_tokens.<name>, webhook_email_tags.<name>, or store.<name>
does not affect calls inside this module. Callers that resolve a
name through a module attribute at call time (email alert dispatch
reads these names off store) still see a patch applied to that
module, exactly as before the split.
"""

import dbconn
import timeutil

_utc_now = timeutil.utc_now_iso
_connect = dbconn.connect


def claim_alert_email(db_path, alert_id) -> bool:
    """Claim the one email attempt for an alert. Exactly one caller
    wins, so re-dispatch can never send a duplicate; a failed send is
    best effort and is not retried, matching webhook delivery."""
    if not alert_id:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE alerts SET email_claimed_at = ?"
            " WHERE id = ? AND email_claimed_at IS NULL",
            (_utc_now(), alert_id),
        )
        return cur.rowcount > 0


def release_alert_email(db_path, alert_id) -> None:
    """Undo a claim when the send never got queued, so a later dispatch
    can retry instead of the alert losing its one attempt to a full
    queue."""
    if not alert_id:
        return
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE alerts SET email_claimed_at = NULL WHERE id = ?",
            (alert_id,),
        )


def get_alert_email_target(db_path, dataset_id):
    """The verified owner address for email alerts, or None unless the
    dataset opted in and the owner verified an address."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT u.email FROM datasets d"
            " JOIN users u ON u.id = d.user_id"
            " JOIN dataset_settings s ON s.dataset_id = d.id"
            " WHERE d.id = ? AND s.email_alerts = 1"
            " AND u.email IS NOT NULL AND u.email_verified_at IS NOT NULL",
            (dataset_id,),
        ).fetchone()
        return row["email"] if row else None
