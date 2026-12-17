"""Ops step-up re-auth audit writers (track HP).

Extracted verbatim from reauth.py; reauth re-exports every name
here so existing callers are unchanged. Leaf module: imports
audit, dbconn, and the standard library only; never imports
reauth or store. Patch target for the audit writers is this
module (reauth_audit), not reauth.
"""

import audit as _audit_module
import dbconn

_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table

_connect = dbconn.connect


def audit_ops_reauth_failure(db_path, actor_user_id,
                             action, pool="ops",
                             dataset_id=None):
    """Audit a failed step-up password check (track
    BV; signing pool track DC). Action name only,
    never the password or any secret value."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        if pool == "ops":
            _audit(
                conn,
                "previous_secret_ops_reauth_failed",
                "Admin ops step-up password check failed",
                actor_user_id=actor_user_id, action=action)
        else:
            _audit(
                conn, "webhook_signing_step_up_failed",
                "Webhook signing step-up password "
                "check failed",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id, action=action)


def audit_ops_reauth_spray_lock(db_path, actor_user_id,
                                action, scope,
                                pool="ops",
                                dataset_id=None):
    """Audit a spray-cap refusal (track BY). Scope and
    action names only, never the address or password."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        # One audit per scope per window (track BY
        # review): locked refusals are cheap to trigger
        # and must not flood the audit log.
        event = (
            "previous_secret_ops_reauth_spray_locked"
            if pool == "ops" else
            "webhook_signing_step_up_spray_locked")
        recent = conn.execute(
            "SELECT 1 FROM audit_log WHERE event_type = ? "
            "AND metadata_json LIKE ? "
            "AND created_at >= datetime('now', "
            "'-15 minutes') LIMIT 1",
            (event,
             '%"scope": "' + scope + '"%')).fetchone()
        if recent:
            return
        _audit(
            conn, event,
            "Admin ops step-up locked by spray limit"
            if pool == "ops" else
            "Webhook signing step-up locked by "
            "spray limit",
            actor_user_id=actor_user_id, action=action,
            dataset_id=dataset_id, scope=scope)


def audit_ops_reauth_inflight_refusal(db_path,
                                      actor_user_id,
                                      action, pool="ops",
                                      dataset_id=None):
    """Audit an in-flight saturation refusal (track
    CE). Action name only, never the address or
    password; one audit per window so cheap refusals
    cannot flood the log."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        event = (
            "previous_secret_ops_reauth_inflight_refused"
            if pool == "ops" else
            "webhook_signing_step_up_inflight_refused")
        recent = conn.execute(
            "SELECT 1 FROM audit_log WHERE event_type = ? "
            "AND created_at >= datetime('now', "
            "'-15 minutes') LIMIT 1",
            (event,)).fetchone()
        if recent:
            return
        _audit(
            conn, event,
            "Admin ops step-up refused, checks in flight"
            if pool == "ops" else
            "Webhook signing step-up refused, "
            "checks in flight",
            actor_user_id=actor_user_id, action=action,
            dataset_id=dataset_id)
