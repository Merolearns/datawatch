"""Webhook signing secret transitions (track QM).

Extracted verbatim from signing_writes.py; signing_writes
re-exports every name here so existing callers are unchanged,
and signing and store re-export them onward. This leaf owns the
shared signing state vocabulary (the overlap choices, the
SigningStateChanged refusal, and the _SIGNING_ANY sentinel) plus
the two transition writes: ending a rotation overlap early and
revoking a secret. The create and rotate write stays in
signing_writes and binds these same objects from here, so the
sentinel and the exception keep one identity across the whole
chain. Leaf dependencies only: signing_purge, dbconn, audit, and
the standard library. Patch the transition helpers here, not on
signing_writes: the transition path resolves its globals in this
leaf.
"""

import audit as _audit_module
import dbconn
from signing_purge import (
    _ensure_signing_columns,
    _purge_expired_overlap,
    _signing_moment,
)

_audit = _audit_module._audit
_connect = dbconn.connect


SIGNING_OVERLAP_CHOICES = (0, 3600, 86400, 604800)


class SigningStateChanged(Exception):
    """The signing state changed under a transition
    (track DC review): a concurrent rotate, revoke,
    or end-overlap won, so this attempt must refuse
    plainly instead of overwriting the winner."""


_SIGNING_ANY = object()


def end_webhook_signing_overlap(db_path, dataset_id,
                                actor_user_id=None,
                                now=None,
                                expected_overlap_until=
                                _SIGNING_ANY):
    """End a rotation overlap early (track DC): the
    previous secret stops signing at once. Audited
    with both fingerprints and the scheduled end.
    Returns True when an active overlap ended."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _ensure_signing_columns(conn):
            return False
        _purge_expired_overlap(conn, dataset_id, moment)
        row = conn.execute(
            "SELECT fingerprint, previous_fingerprint,"
            " overlap_until FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if (row is None or not row["overlap_until"]
                or row["overlap_until"]
                <= moment.isoformat()):
            return False
        if (expected_overlap_until is not _SIGNING_ANY
                and row["overlap_until"]
                != expected_overlap_until):
            raise SigningStateChanged(
                "signing state changed")
        cur = conn.execute(
            "UPDATE webhook_signing_secrets SET"
            " previous_secret_enc = NULL,"
            " previous_fingerprint = NULL,"
            " overlap_until = NULL"
            " WHERE dataset_id = ?"
            " AND overlap_until = ?",
            (dataset_id, row["overlap_until"]))
        if cur.rowcount:
            _audit(
                conn, "webhook_signing_overlap_ended",
                "Webhook signing overlap ended early; "
                "the previous secret stops signing",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                previous_fingerprint=(
                    row["previous_fingerprint"]),
                new_fingerprint=row["fingerprint"],
                overlap_until=row["overlap_until"],
            )
        return cur.rowcount > 0


def revoke_webhook_signing_secret(db_path, dataset_id,
                                  actor_user_id=None,
                                  expected_fingerprint=
                                  _SIGNING_ANY):
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_signing_columns(conn)
        prior = conn.execute(
            "SELECT fingerprint, previous_fingerprint,"
            " overlap_until FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if expected_fingerprint is not _SIGNING_ANY:
            current_fingerprint = (
                prior["fingerprint"] if prior else None)
            if current_fingerprint != expected_fingerprint:
                raise SigningStateChanged(
                    "signing state changed")
        cur = conn.execute(
            "DELETE FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        )
        if cur.rowcount:
            _audit(
                conn, "webhook_signing_revoked",
                "Webhook signing secret revoked",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                old_fingerprint=(
                    prior["fingerprint"]
                    if prior else None),
                previous_fingerprint=(
                    prior["previous_fingerprint"]
                    if prior else None),
                had_overlap=bool(
                    prior and prior["overlap_until"]),
            )
        return cur.rowcount > 0
