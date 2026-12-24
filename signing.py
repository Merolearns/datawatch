"""Webhook signing secrets (track EI store split).

Extracted verbatim from store.py; store re-exports every name here so
existing callers are unchanged. Leaf dependencies only: dbconn,
timeutil, audit, and the standard library.
"""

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


# Track KI: signing secret reads live in
# signing_read.py; re-exported here so every existing
# caller is unchanged. Patch the read helpers on
# signing_read, not here: the read path resolves its
# globals in the leaf.
from signing_read import (  # noqa: E402,F401
    _SIGNING_TABLE_MISSING,
    _signing_row,
    get_webhook_signing_secret,
    get_webhook_signing_secrets,
    webhook_signing_status,
)


# Track OM: signing secret writes and transitions live in
# signing_writes.py; re-exported here so every existing
# caller is unchanged. Patch the write helpers on
# signing_writes, not here: the write path resolves its
# globals in the leaf.
from signing_writes import (  # noqa: E402,F401
    SIGNING_OVERLAP_CHOICES,
    SigningStateChanged,
    _SIGNING_ANY,
    end_webhook_signing_overlap,
    revoke_webhook_signing_secret,
    set_webhook_signing_secret,
)
