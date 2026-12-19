"""Pending-contract holding (track MD).

Extracted verbatim from create_tokens.py: the token hash
helper and the pending-contract hold and one-time claim.
create_tokens re-exports every name here so existing
callers are unchanged. Leaf module: imports dbconn and
the standard library only. create_token_pending is
canonical for patching these functions.
"""

import hashlib
import json

import dbconn

_connect = dbconn.connect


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
