"""Create-token payload fingerprints (track KP).

Extracted verbatim from create_tokens.py: canonical payload
serialization, the legacy unkeyed fingerprint, the keyed
HMAC fingerprint, and the candidate list for identical
retries across secret generations. create_tokens re-exports
every name here so existing callers are unchanged. Leaf
module: imports create_token_keys and the standard library
only; never imports create_tokens, secret_tokens, or store.
create_token_fingerprints is canonical for patching these
functions; rebinding a name on create_tokens does not
affect leaf-internal calls.
"""

import hashlib
import hmac
import json

import create_token_keys

_secret_ring = create_token_keys._secret_ring
legacy_fingerprint_accepted = (
    create_token_keys.legacy_fingerprint_accepted)


def _canonical_payload(payload):
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
    )


def _create_fingerprint(payload):
    """Legacy unkeyed fingerprint. Kept only so claims recorded
    before track BI still replay until
    LEGACY_FINGERPRINT_SUNSET; new claims store the keyed
    form and the legacy values age out with their claims."""
    return hashlib.sha256(
        _canonical_payload(payload).encode()).hexdigest()


def _keyed_create_fingerprint(secret, kind, user_id, payload,
                              key_id=None):
    """HMAC fingerprint, domain-separated per form kind and
    bound to the account, so a leaked database does not let
    anyone test guessed contract contents against stored
    fingerprints offline or correlate identical payloads
    across accounts. With a key id the stored form is
    v2:<key id>:<hmac> and the id is inside the signed
    message; without one it is the track-BI v1 form, kept
    as a verification candidate for claims recorded before
    key ids existed."""
    if key_id:
        return f"v2:{key_id}:" + hmac.new(
            secret.encode(),
            f"datawatch-create-fingerprint:v2:{key_id}:"
            f"{kind}:{user_id}:"
            f"{_canonical_payload(payload)}".encode(),
            hashlib.sha256,
        ).hexdigest()
    return "v1:" + hmac.new(
        secret.encode(),
        f"datawatch-create-fingerprint:v1:{kind}:{user_id}:"
        f"{_canonical_payload(payload)}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _create_fingerprint_candidates(
        secret, previous_secret, kind, user_id, payload,
        key_id=None, previous_key_id=None, now=None):
    """(primary, candidates) for one payload. The primary is
    what a new claim stores: always the current key. The
    candidate list is every stored form an identical retry
    may legitimately carry: the current key, the previous
    key during a rotation window, the track-BI v1 form under
    either configured secret, and the legacy unkeyed form
    until its sunset. Without a secret the legacy form is
    both, preserving direct-caller behavior."""
    legacy = _create_fingerprint(payload)
    ring = _secret_ring(
        secret, previous_secret, key_id, previous_key_id)
    if not ring:
        return legacy, [legacy]
    primary = _keyed_create_fingerprint(
        ring[0][1], kind, user_id, payload, key_id=ring[0][0])
    candidates = [primary]
    for kid, value in ring:
        candidates.append(_keyed_create_fingerprint(
            value, kind, user_id, payload, key_id=kid))
        candidates.append(_keyed_create_fingerprint(
            value, kind, user_id, payload))
    if legacy_fingerprint_accepted(now):
        candidates.append(legacy)
    return primary, list(dict.fromkeys(candidates))
