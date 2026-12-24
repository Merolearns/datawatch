"""Webhook signing secret writes and transitions (track OM).

Extracted verbatim from signing.py; signing re-exports every name
here so existing callers are unchanged. Leaf dependencies only:
signing_crypto, signing_purge, dbconn, audit, and the standard
library. Patch the write helpers here, not on signing: the write
path resolves its globals in this leaf.
"""

from datetime import timedelta

import audit as _audit_module
import dbconn
from signing_crypto import (
    _decrypt_signing_secret,
    _encrypt_signing_secret,
    signing_secret_fingerprint,
)
from signing_purge import (
    _ensure_signing_columns,
    _signing_moment,
)

# Track QM: the transition writes (ending an overlap early
# and revoking a secret) and the shared signing state
# vocabulary live in signing_transitions.py; re-exported
# here so every existing caller is unchanged. Patch the
# transition helpers on signing_transitions, not here: the
# transition path resolves its globals in the leaf. The
# create and rotate write below binds the same sentinel,
# exception, and choices objects from the leaf, so identity
# holds across the chain.
from signing_transitions import (  # noqa: E402,F401
    SIGNING_OVERLAP_CHOICES,
    SigningStateChanged,
    _SIGNING_ANY,
    end_webhook_signing_overlap,
    revoke_webhook_signing_secret,
)

_audit = _audit_module._audit
_connect = dbconn.connect


# --- Webhook signing secrets (track DA) ---
#
# A signing secret cannot be stored as a plain hash the way
# an API key is: the server needs the secret itself to
# compute each delivery signature. It is encrypted at rest
# under a subkey derived from the app secret, with a hashed
# fingerprint for identification. The raw secret is shown
# once at generation and never rendered, exported, or
# logged again. Without DATAWATCH_SECRET the encryption
# key is per-process, matching the ephemeral session
# secret, so a restart makes stored secrets undecryptable
# and deliveries pause until rotation. Track DC adds
# rotation overlap: the previous secret, encrypted the
# same way, keeps signing beside the new one until an
# owner-chosen window ends or the owner ends it early.


def set_webhook_signing_secret(db_path, dataset_id, raw,
                               actor_user_id=None,
                               overlap_seconds=0,
                               now=None,
                               expected_fingerprint=
                               _SIGNING_ANY):
    """Store a generated secret encrypted. Rotation
    with an overlap window keeps the previous secret
    signing beside the new one until the window ends
    (track DC); without one, rotation replaces the
    old secret at once. A previous secret that cannot
    be decrypted under the current server secret is
    never carried into overlap, because it could not
    sign. Returns the new fingerprint."""
    if overlap_seconds not in SIGNING_OVERLAP_CHOICES:
        raise ValueError("unsupported overlap window")
    fingerprint = signing_secret_fingerprint(raw)
    moment = _signing_moment(now)
    stamp = moment.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_signing_columns(conn)
        prior = conn.execute(
            "SELECT secret_enc, fingerprint"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        existed = prior is not None
        if expected_fingerprint is not _SIGNING_ANY:
            current_fingerprint = (
                prior["fingerprint"] if prior else None)
            if current_fingerprint != expected_fingerprint:
                raise SigningStateChanged(
                    "signing state changed")
        previous_enc = None
        previous_fingerprint = None
        overlap_until = None
        overlap_unusable = False
        if existed and overlap_seconds:
            prior_raw = _decrypt_signing_secret(
                prior["secret_enc"], dataset_id)
            if prior_raw is None:
                overlap_unusable = True
            else:
                previous_enc = _encrypt_signing_secret(
                    prior_raw, dataset_id,
                    slot="previous")
                previous_fingerprint = (
                    prior["fingerprint"])
                overlap_until = (
                    moment + timedelta(
                        seconds=overlap_seconds)
                ).isoformat()
        conn.execute(
            "INSERT INTO webhook_signing_secrets"
            " (dataset_id, secret_enc, fingerprint,"
            "  created_at, updated_at,"
            "  previous_secret_enc,"
            "  previous_fingerprint, overlap_until)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(dataset_id) DO UPDATE SET"
            "  secret_enc = excluded.secret_enc,"
            "  fingerprint = excluded.fingerprint,"
            "  updated_at = excluded.updated_at,"
            "  previous_secret_enc ="
            "   excluded.previous_secret_enc,"
            "  previous_fingerprint ="
            "   excluded.previous_fingerprint,"
            "  overlap_until = excluded.overlap_until",
            (dataset_id,
             _encrypt_signing_secret(raw, dataset_id),
             fingerprint, stamp, stamp, previous_enc,
             previous_fingerprint, overlap_until),
        )
        _audit(
            conn,
            "webhook_signing_rotated" if existed
            else "webhook_signing_created",
            "Webhook signing secret "
            + ("rotated" if existed else "created"),
            actor_user_id=actor_user_id,
            dataset_id=dataset_id,
            old_fingerprint=(
                prior["fingerprint"] if prior else None),
            new_fingerprint=fingerprint,
            overlap_seconds=(
                overlap_seconds if overlap_until else 0),
            overlap_unusable=overlap_unusable,
        )
        if overlap_until:
            _audit(
                conn, "webhook_signing_overlap_started",
                "Webhook signing overlap started; the "
                "previous secret keeps signing until "
                "the window ends",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                previous_fingerprint=previous_fingerprint,
                new_fingerprint=fingerprint,
                overlap_until=overlap_until,
                overlap_seconds=overlap_seconds,
            )
    return fingerprint
