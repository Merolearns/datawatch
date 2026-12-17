"""Webhook signing secrets (track EI store split).

Extracted verbatim from store.py; store re-exports every name here so
existing callers are unchanged. Leaf dependencies only: dbconn,
timeutil, audit, and the standard library.
"""

from datetime import timedelta

import audit as _audit_module
import dbconn
import timeutil

_audit = _audit_module._audit
_add_column_if_missing = dbconn.add_column_if_missing


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


_connect = dbconn.connect

# Track GQ: signing secret encryption lives in
# signing_crypto.py; re-exported here so every existing
# caller is unchanged.
from signing_crypto import (  # noqa: E402,F401
    _EPHEMERAL_SIGNING_SALT,
    _decrypt_signing_secret,
    _encrypt_signing_secret,
    _signing_keys,
    _signing_keystream,
    signing_secret_fingerprint,
)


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


SIGNING_OVERLAP_CHOICES = (0, 3600, 86400, 604800)


class SigningStateChanged(Exception):
    """The signing state changed under a transition
    (track DC review): a concurrent rotate, revoke,
    or end-overlap won, so this attempt must refuse
    plainly instead of overwriting the winner."""


_SIGNING_ANY = object()


# Track GX: overlap purge machinery lives in
# signing_purge.py; re-exported here so every existing
# caller is unchanged. Patch the purge constants and
# helpers on signing_purge, not here: the purge loop
# resolves its globals in the leaf.
from signing_purge import (  # noqa: E402,F401
    SIGNING_PURGE_BATCH,
    SIGNING_PURGE_INTERRUPTED_SECONDS,
    SIGNING_PURGE_MAX_RETRIES,
    SIGNING_PURGE_STUCK_SECONDS,
    _ensure_signing_columns,
    _ensure_signing_purge_meta,
    _purge_expired_overlap,
    _record_signing_purge_progress,
    _record_signing_purge_run,
    _record_signing_purge_start,
    _signing_moment,
    purge_expired_signing_overlaps,
    signing_overlap_counts,
    signing_overlap_purge_status,
)


_SIGNING_TABLE_MISSING = object()


def _signing_row(db_path, dataset_id, moment):
    """The signing row as a dict, None when no secret
    is set, or _SIGNING_TABLE_MISSING on a database
    that predates signing. Reads first; only an
    expired overlap takes the write lock to clear
    and audit itself, so normal deliveries never
    serialize on it (track DC review)."""
    with _connect(db_path) as conn:
        if not _ensure_signing_columns(conn):
            return _SIGNING_TABLE_MISSING
        row = conn.execute(
            "SELECT secret_enc, fingerprint, created_at,"
            " updated_at, previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if (row is None or not row["overlap_until"]
                or row["overlap_until"]
                > moment.isoformat()):
            return dict(row) if row else None
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _purge_expired_overlap(conn, dataset_id, moment)
        row = conn.execute(
            "SELECT secret_enc, fingerprint, created_at,"
            " updated_at, previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
    return dict(row) if row else None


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


def get_webhook_signing_secret(db_path, dataset_id):
    """The current raw secret for signing, or None
    when unset or undecryptable under the current
    app secret."""
    secrets = get_webhook_signing_secrets(
        db_path, dataset_id)
    return secrets[0] if secrets else None


def get_webhook_signing_secrets(db_path, dataset_id,
                                now=None):
    """Raw secrets that must sign the next delivery:
    the current secret, plus the previous one while
    its overlap window runs (track DC). Empty when
    signing is off or when any active secret cannot
    be decrypted, so callers fail closed instead of
    silently signing with fewer secrets than the
    receiver was told to expect."""
    moment = _signing_moment(now)
    row = _signing_row(db_path, dataset_id, moment)
    if row is _SIGNING_TABLE_MISSING:
        return []
    if row is None:
        return []
    current = _decrypt_signing_secret(
        row["secret_enc"], dataset_id)
    if current is None:
        return []
    secrets = [current]
    if (row["previous_secret_enc"]
            and row["overlap_until"]
            and row["overlap_until"] > moment.isoformat()):
        previous = _decrypt_signing_secret(
            row["previous_secret_enc"], dataset_id,
            slot="previous")
        if previous is None:
            return []
        secrets.append(previous)
    return secrets


def webhook_signing_status(db_path, dataset_id,
                           now=None):
    """Fingerprints, dates, and overlap state for
    display, never a secret. usable is False when
    an active secret cannot be decrypted under the
    current app secret."""
    moment = _signing_moment(now)
    row = _signing_row(db_path, dataset_id, moment)
    if row is _SIGNING_TABLE_MISSING:
        return None
    if row is None:
        return None
    overlap_active = bool(
        row["previous_secret_enc"]
        and row["overlap_until"]
        and row["overlap_until"] > moment.isoformat())
    usable = _decrypt_signing_secret(
        row["secret_enc"], dataset_id) is not None
    if usable and overlap_active:
        usable = _decrypt_signing_secret(
            row["previous_secret_enc"],
            dataset_id, slot="previous") is not None
    return {
        "fingerprint": row["fingerprint"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "usable": usable,
        "previous_fingerprint": (
            row["previous_fingerprint"]
            if overlap_active else None),
        "overlap_until": (
            row["overlap_until"]
            if overlap_active else None),
        "overlap_active": overlap_active,
    }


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

