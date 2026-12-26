"""Create-token signing, issuance, and verification (track UA).

Extracted verbatim from create_tokens.py: the seven-day
max age, the token signature, and the issue and verify
functions. create_tokens re-exports every name here so
existing callers are unchanged, and secret_tokens and
store keep binding them from create_tokens. Leaf module:
imports create_token_keys and the standard library only;
never imports create_tokens, secret_tokens, or store.

create_token_signing is canonical for patching these
functions and the max age. Rebinding a name on
create_tokens does not affect leaf-internal calls: the
verify function reads this module's own CREATE_TOKEN_MAX_AGE
and the key helpers bound here from create_token_keys, the
same objects create_tokens binds. The moved functions
pickle under this module's path; pickles written against
the old create_tokens path still resolve through the
create_tokens re-export, while pickles written against
this path would not unpickle on a pre-UA rollback build.
"""

import hashlib
import hmac
import secrets
import time

import create_token_keys

DEFAULT_KEY_ID = create_token_keys.DEFAULT_KEY_ID
_valid_key_id = create_token_keys._valid_key_id
_secret_ring = create_token_keys._secret_ring
legacy_token_accepted = (
    create_token_keys.legacy_token_accepted)


CREATE_TOKEN_MAX_AGE = 7 * 24 * 3600

def _create_token_sig(secret, user_id, epoch, issued, raw,
                      key_id=None):
    # Epoch-bound tokens (track BI) use a v2 domain so a token
    # issued before a password change, which bumps the account
    # session version folded into the epoch, no longer
    # validates as an unclaimed create capability. Tokens
    # issued without an epoch keep the original signature so
    # direct store callers and tests are unchanged. Key-id
    # tokens (track BJ) use a v3 domain carrying the key id,
    # so the id in the token cannot be swapped to point
    # verification at a different configured secret.
    if key_id:
        message = (
            f"v3:{key_id}:{user_id}:{epoch}:{issued}:{raw}")
    elif epoch:
        message = f"v2:{user_id}:{epoch}:{issued}:{raw}"
    else:
        message = f"{user_id}:{issued}:{raw}"
    return hmac.new(
        secret.encode(), message.encode(), hashlib.sha256,
    ).hexdigest()[:32]


def issue_create_token(secret, user_id, epoch="", key_id=None):
    """Server-issued one-time create token, signed for this
    user, so a token planted in a draft or form by someone
    else can never bind a later submission (token fixation).
    192 bits of randomness; separate from the CSRF token.
    Shared by the builder, contract import, and clone forms.
    The signed issuance time bounds an unclaimed token to
    seven days, so a stale cached form is not a live create
    capability forever. The trailing key id names the secret
    generation that signed it, so verification after a
    rotation knows which configured secret to check.
    """
    issued = int(time.time())
    raw = secrets.token_urlsafe(24)
    kid = _valid_key_id(key_id, DEFAULT_KEY_ID)
    sig = _create_token_sig(
        secret, user_id, epoch, issued, raw, key_id=kid)
    return f"{issued}.{raw}.{sig}.{kid}"


def valid_create_token(secret, user_id, token, epoch="",
                       previous_secret="", key_id=None,
                       previous_key_id=None, now=None):
    """The token itself when its signature checks out for this
    user and it was issued within seven days, else ""
    (treated as no token: creates normally with no duplicate
    protection, never binds). A key-id token verifies only
    against the configured secret carrying that id (current
    or previous during a rotation window); a pre-key-id
    three-part token verifies against either configured
    secret with its original signature, until the legacy
    token sunset (track BN), after which it never verifies."""
    parts = (token or "").split(".")
    if len(parts) not in (3, 4):
        return ""
    issued, raw, sig = parts[:3]
    if not raw or not sig or not issued.isdigit():
        return ""
    if not 0 <= int(time.time()) - int(issued) \
            <= CREATE_TOKEN_MAX_AGE:
        return ""
    ring = _secret_ring(
        secret, previous_secret, key_id, previous_key_id)
    if len(parts) == 4:
        token_kid = parts[3]
        candidates = [
            (kid, value) for kid, value in ring
            if kid == token_kid]
        for kid, value in candidates:
            want = _create_token_sig(
                value, user_id, epoch, issued, raw,
                key_id=kid)
            if hmac.compare_digest(sig, want):
                return token
        return ""
    if not legacy_token_accepted(now):
        return ""
    for _kid, value in ring:
        want = _create_token_sig(
            value, user_id, epoch, issued, raw)
        if hmac.compare_digest(sig, want):
            return token
    return ""
