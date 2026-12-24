"""Create-token machinery (track FZ).

Extracted verbatim from secret_tokens.py: create-token
constants, signed create tokens, claim fingerprints, and
invalid token throttling. Pending contracts live in
create_token_pending (track MD) and claim storage lives in
create_token_claims (track OT); both are re-exported here.
secret_tokens re-exports every name here so existing
callers are unchanged. Leaf module: imports dbconn,
timeutil, and the standard library only. create_tokens is
canonical for patching the functions resident here; the
claim functions are patched on create_token_claims.
"""

import hashlib
import hmac
import secrets
import time

import create_token_claims
import create_token_fingerprints
import create_token_keys
import create_token_pending
import dbconn
import timeutil

_add_column_if_missing = dbconn.add_column_if_missing
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso

DEFAULT_KEY_ID = create_token_keys.DEFAULT_KEY_ID
DEFAULT_PREVIOUS_KEY_ID = (
    create_token_keys.DEFAULT_PREVIOUS_KEY_ID)
LEGACY_FINGERPRINT_SUNSET = (
    create_token_keys.LEGACY_FINGERPRINT_SUNSET)
LEGACY_TOKEN_SUNSET = create_token_keys.LEGACY_TOKEN_SUNSET
valid_key_id_format = create_token_keys.valid_key_id_format
_valid_key_id = create_token_keys._valid_key_id
_secret_ring = create_token_keys._secret_ring
legacy_token_accepted = (
    create_token_keys.legacy_token_accepted)
legacy_fingerprint_accepted = (
    create_token_keys.legacy_fingerprint_accepted)
_canonical_payload = (
    create_token_fingerprints._canonical_payload)
_create_fingerprint = (
    create_token_fingerprints._create_fingerprint)
_keyed_create_fingerprint = (
    create_token_fingerprints._keyed_create_fingerprint)
_create_fingerprint_candidates = (
    create_token_fingerprints._create_fingerprint_candidates)
_token_key = create_token_pending._token_key
add_pending_contract = (
    create_token_pending.add_pending_contract)
take_pending_contract = (
    create_token_pending.take_pending_contract)
_claim_create_token = (
    create_token_claims._claim_create_token)
_record_create_token = (
    create_token_claims._record_create_token)


CREATE_TOKEN_MAX_AGE = 7 * 24 * 3600
INVALID_CREATE_TOKEN_LIMIT = 10
INVALID_CREATE_TOKEN_WINDOW = 900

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


def create_token_claimed(db_path, user_id, token):
    """True when this token already created a dataset for the
    user. Possession of the 192-bit raw token is the proof, so
    a claimed token still replays after a password change
    invalidates its epoch-bound signature; only unclaimed
    tokens die with the epoch."""
    if not token or len(token) > 200:
        return False
    with _connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS builder_create_tokens ("
            "user_id INTEGER NOT NULL, token_hash TEXT NOT NULL, "
            "dataset_id INTEGER NOT NULL, created_at TEXT NOT NULL, "
            "fingerprint TEXT, "
            "PRIMARY KEY (user_id, token_hash))"
        )
        row = conn.execute(
            "SELECT 1 FROM builder_create_tokens "
            "WHERE user_id = ? AND token_hash = ?",
            (user_id, hashlib.sha256(token.encode()).hexdigest()),
        ).fetchone()
    return row is not None


def record_invalid_create_token(db_path, user_id):
    """Record one invalid or unsigned create-token attempt and
    return the count inside the window. Only the account and
    time are stored, never the token value. Callers refuse
    plainly once the count passes the limit."""
    now = time.time()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS "
            "create_token_invalid_attempts ("
            "user_id INTEGER NOT NULL, attempted_at REAL NOT NULL)"
        )
        conn.execute(
            "DELETE FROM create_token_invalid_attempts "
            "WHERE user_id = ? AND attempted_at <= ?",
            (user_id, now - INVALID_CREATE_TOKEN_WINDOW),
        )
        count = conn.execute(
            "SELECT COUNT(*) FROM create_token_invalid_attempts "
            "WHERE user_id = ?",
            (user_id,),
        ).fetchone()[0]
        # Attempts past the limit are not recorded, so retrying
        # during a refusal never extends the wait.
        if count <= INVALID_CREATE_TOKEN_LIMIT:
            conn.execute(
                "INSERT INTO create_token_invalid_attempts "
                "(user_id, attempted_at) VALUES (?, ?)",
                (user_id, now),
            )
            count += 1
        return count
