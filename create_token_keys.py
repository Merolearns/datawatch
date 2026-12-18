"""Create-token key ring and legacy sunsets (track JQ).

Extracted verbatim from create_tokens.py: key id labels and
validation, the secret ring, and the legacy sunset checks.
create_tokens re-exports every name here so existing
callers are unchanged. Leaf module: imports timeutil and
the standard library only. create_token_keys is canonical
for patching these functions; rebinding a name on
create_tokens does not affect leaf-internal calls.
"""

from datetime import datetime, timezone

import timeutil


# Secret rotation (track BJ): every new token signature and
# claim fingerprint carries a key id, so the operator can
# rotate DATAWATCH_SECRET by moving the old value to
# DATAWATCH_SECRET_PREVIOUS for one rotation window. New
# tokens and claims always use the current key; verification
# also accepts the previous key, so an identical retry after
# rotation still replays instead of reading as an edited
# mismatch. Key ids are operator labels, never derived from
# the secret value.
DEFAULT_KEY_ID = "current"
DEFAULT_PREVIOUS_KEY_ID = "previous"

# Legacy unkeyed fingerprints (pre-track-BI claims) stop
# being accepted on this date. Keyed fingerprints shipped
# 2026-12-14 and claims live seven days, so every legacy
# claim has aged out long before; the fixed date only bounds
# how long the acceptance code path stays live. After the
# sunset an identical retry of a legacy claim reads as a
# mismatch (409, nothing created), never a silent duplicate.
LEGACY_FINGERPRINT_SUNSET = datetime(
    2027, 1, 14, tzinfo=timezone.utc)

# Pre-key-id three-part create tokens (issued before track
# BJ) stop verifying on the same date. Every token issued
# since carries a key id and tokens live seven days, so no
# legitimate three-part token can still be live then; the
# fixed date only bounds how long the acceptance code path
# stays live. After the sunset a three-part token is
# treated as no token: the create runs without duplicate
# protection and never binds, same as an unsigned form.
LEGACY_TOKEN_SUNSET = LEGACY_FINGERPRINT_SUNSET


def valid_key_id_format(key_id):
    """True when a configured key id is a usable label:
    1 to 32 letters, digits, dashes, or underscores. The id
    travels inside tokens and fingerprints, so anything
    else (spaces, dots, empty) would corrupt parsing or
    silently fall back to a default label that matches no
    issued token."""
    return isinstance(key_id, str) \
        and 1 <= len(key_id) <= 32 \
        and all(c.isalnum() or c in "-_" for c in key_id)


def _valid_key_id(key_id, fallback):
    if valid_key_id_format(key_id):
        return key_id
    return fallback


def _secret_ring(secret, previous_secret="", key_id=None,
                 previous_key_id=None):
    """[(key_id, secret)] current first, previous second when
    configured. An empty current secret yields an empty ring
    (direct store callers without a secret keep legacy
    behavior)."""
    ring = []
    if secret:
        ring.append((
            _valid_key_id(key_id, DEFAULT_KEY_ID), secret))
    if previous_secret:
        ring.append((
            _valid_key_id(
                previous_key_id, DEFAULT_PREVIOUS_KEY_ID),
            previous_secret))
    return ring


def legacy_token_accepted(now=None):
    """True while pre-key-id three-part create tokens still
    verify; False from LEGACY_TOKEN_SUNSET on."""
    moment = now or timeutil.utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < LEGACY_TOKEN_SUNSET


def legacy_fingerprint_accepted(now=None):
    """True while legacy unkeyed claim fingerprints still
    replay; False from LEGACY_FINGERPRINT_SUNSET on."""
    moment = now or timeutil.utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < LEGACY_FINGERPRINT_SUNSET
