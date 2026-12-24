"""Create-token claim storage (track OT).

Extracted verbatim from create_tokens.py: the claimed
create-token lookup and the claim record, both operating on
the builder_create_tokens table inside the caller's
transaction. create_tokens re-exports both names and
secret_tokens re-exports them onward, so existing callers
are unchanged. Leaf module: imports dbconn, timeutil, and
the standard library only. create_token_claims is
canonical for patching these functions.
"""

import hashlib
import hmac
from datetime import timedelta

import dbconn
import timeutil

_add_column_if_missing = dbconn.add_column_if_missing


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
