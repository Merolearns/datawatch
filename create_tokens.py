"""Create-token machinery (track FZ).

Extracted verbatim from secret_tokens.py: create-token
constants, key id labels, the secret ring, legacy sunset
checks, signed create tokens, claim fingerprints, invalid
token throttling, and pending contracts. secret_tokens
re-exports every name here so existing callers are
unchanged. Leaf module: imports dbconn, timeutil, and the
standard library only. create_tokens is canonical for
patching these functions.
"""

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone

import dbconn
import timeutil

_add_column_if_missing = dbconn.add_column_if_missing
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


CREATE_TOKEN_MAX_AGE = 7 * 24 * 3600
INVALID_CREATE_TOKEN_LIMIT = 10
INVALID_CREATE_TOKEN_WINDOW = 900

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


def _claim_create_token(conn, user_id, token, fingerprint,
                        kind="builder", source_id=None,
                        result_name=None, legacy_fingerprint=None):
    """Look up a claimed create token inside the caller's
    immediate transaction. Returns (dataset_id, state) with
    state replay, mismatch, gone, or expired when the token
    already created a dataset, else None. The seven-day
    window starts at first successful creation and never
    slides; an expired claim is a 409 state, never a silent
    second create or resurrection. Only the token hash, a
    payload fingerprint, and (for clones) the source id and
    resulting name are stored, so a retry after the source
    was deleted can still be checked for a changed source
    or name even though the source contract is unknowable.
    """
    cutoff = (timeutil.utc_now()
              - timedelta(days=7)).isoformat()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS builder_create_tokens ("
        "user_id INTEGER NOT NULL, token_hash TEXT NOT NULL, "
        "dataset_id INTEGER NOT NULL, created_at TEXT NOT NULL, "
        "fingerprint TEXT, "
        "PRIMARY KEY (user_id, token_hash))"
    )
    for column, decl in (
            ("fingerprint", "TEXT"), ("kind", "TEXT"),
            ("source_id", "INTEGER"), ("result_name", "TEXT")):
        _add_column_if_missing(
            conn, "builder_create_tokens", column, decl)
    row = conn.execute(
        "SELECT dataset_id, fingerprint, kind, created_at, "
        "source_id, result_name FROM builder_create_tokens "
        "WHERE user_id = ? AND token_hash = ?",
        (user_id, hashlib.sha256(token.encode()).hexdigest()),
    ).fetchone()
    if row is None:
        return None
    if row[3] <= cutoff:
        return row[0], "expired"
    alive = conn.execute(
        "SELECT 1 FROM datasets WHERE id = ? AND user_id = ?",
        (row[0], user_id),
    ).fetchone()
    if alive is None:
        return row[0], "gone"
    # Rows predating the kind column are builder claims.
    if (row[2] or "builder") != kind:
        return row[0], "mismatch"
    if source_id is not None and row[4] is not None \
            and row[4] != source_id:
        return row[0], "mismatch"
    if result_name and row[5] is not None \
            and row[5] != result_name:
        return row[0], "mismatch"
    if fingerprint is not None and row[1] is not None:
        # fingerprint is one stored form or the candidate
        # list for an identical retry across secret
        # generations; legacy_fingerprint is an extra
        # candidate kept for older callers.
        candidates = (
            list(fingerprint)
            if isinstance(fingerprint, (list, tuple))
            else [fingerprint])
        if legacy_fingerprint is not None:
            candidates.append(legacy_fingerprint)
        # Compare every candidate without short-circuiting,
        # so timing does not reveal which form matched.
        matched = False
        for candidate in candidates:
            matched = hmac.compare_digest(
                row[1], candidate) or matched
        if not matched:
            return row[0], "mismatch"
    return row[0], "replay"


def _record_create_token(conn, user_id, token, dataset_id,
                         fingerprint, kind="builder",
                         source_id=None, result_name=None):
    conn.execute(
        "INSERT INTO builder_create_tokens "
        "(user_id, token_hash, dataset_id, created_at, "
        "fingerprint, kind, source_id, result_name) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, hashlib.sha256(token.encode()).hexdigest(),
         dataset_id,
         timeutil.utc_now().isoformat(), fingerprint,
         kind, source_id, result_name),
    )

def _token_key(token):
    # Only a hash is stored, so a leaked database cannot claim a pending contract.
    return hashlib.sha256(token.encode()).hexdigest()


def add_pending_contract(db_path, token, contract, expires_at, now, max_live):
    """Hold a checked contract until its owner signs up. Returns False when
    max_live unexpired records already exist."""
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM pending_contracts WHERE expires_at <= ?", (now,))
        live = conn.execute("SELECT COUNT(*) FROM pending_contracts").fetchone()[0]
        if live >= max_live:
            return False
        conn.execute(
            "INSERT INTO pending_contracts (token, contract_json, expires_at) VALUES (?, ?, ?)",
            (_token_key(token), json.dumps(contract), expires_at),
        )
        return True


def take_pending_contract(db_path, token, now):
    """One-time claim: delete the record and return its contract, or None
    when it is missing or expired."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "DELETE FROM pending_contracts WHERE token = ? RETURNING contract_json, expires_at",
            (_token_key(token),),
        ).fetchone()
    if row is None or row["expires_at"] <= now:
        return None
    return json.loads(row["contract_json"])

