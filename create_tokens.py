"""Create-token machinery (track FZ).

Extracted verbatim from secret_tokens.py: create-token
constants, signed create tokens, claim fingerprints, and
invalid token throttling. Pending contracts live in
create_token_pending (track MD) and claim storage lives in
create_token_claims (track OT); both are re-exported here.
Signing, issuance, and verification live in
create_token_signing (track UA) and are re-exported here.
secret_tokens re-exports every name here so existing
callers are unchanged. Leaf module: imports dbconn,
timeutil, and the standard library only. create_tokens is
canonical for patching the functions resident here; the
claim functions are patched on create_token_claims and
the signing functions on create_token_signing.
"""

import hashlib
import time

import create_token_claims
import create_token_fingerprints
import create_token_keys
import create_token_pending
import create_token_signing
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


CREATE_TOKEN_MAX_AGE = (
    create_token_signing.CREATE_TOKEN_MAX_AGE)
INVALID_CREATE_TOKEN_LIMIT = 10
INVALID_CREATE_TOKEN_WINDOW = 900

_create_token_sig = (
    create_token_signing._create_token_sig)
issue_create_token = (
    create_token_signing.issue_create_token)
valid_create_token = (
    create_token_signing.valid_create_token)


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
