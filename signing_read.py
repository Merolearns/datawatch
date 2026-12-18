"""Webhook signing secret reads (track KI signing split).

Extracted verbatim from signing.py; signing re-exports every
name here so existing callers are unchanged. Patch the read
helpers and their dependencies on signing_read, not signing:
the read path resolves its globals in this leaf. Note the
read path still writes when an overlap has expired (it
clears and audits itself), so it needs a writable database.
"""

import dbconn
from signing_crypto import _decrypt_signing_secret
from signing_purge import (
    _ensure_signing_columns,
    _purge_expired_overlap,
    _signing_moment,
)

_connect = dbconn.connect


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
