"""Beta acceptance core (track PK).

Recording, state, and receipt for beta terms acceptance,
extracted from pilot.py. The three functions that read the
terms constants take them as required keyword-only injected
arguments: pilot keeps thin wrappers with the original
signatures that pass pilot's current globals at call time,
so patching pilot.BETA_TERMS_VERSION (and the other terms
names) governs exactly as before the split. Called
directly without the injected constants, they fail closed
with TypeError and write nothing. mark_beta_acceptance_
required and _ip_hash read no terms constants and are
re-exported by pilot identically. Patch this module for
the acceptance bodies, pilot for the wrapper seam.
"""

import hashlib
import hmac

from flask import current_app, request

import support_routes

_connect = support_routes._connect
_now = support_routes._now


def mark_beta_acceptance_required(db_path, user_id,
                                  username=""):
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO beta_acceptance_required"
            " (user_id, username, required_at)"
            " VALUES (?, ?, ?)",
            (user_id, username, _now().isoformat()),
        )
        conn.commit()


def record_beta_acceptance(db_path, user_id, ip_hash,
                           username="", method="accept_page",
                           *, BETA_TERMS_VERSION, _terms_hash):
    ua = request.headers.get("User-Agent", "") \
        if request else ""
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO beta_acceptances"
            " (user_id, username, version, accepted_at,"
            " ip_hash, terms_hash, method, ua_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, BETA_TERMS_VERSION,
             _now().isoformat(), ip_hash, _terms_hash(),
             method,
             hashlib.sha256(ua.encode()).hexdigest()),
        )
        conn.commit()


def beta_acceptance_state(db_path, user_id,
                          username=None, created_at=None,
                          now=None, *, BETA_TERMS_VERSION,
                          BETA_GATE_CUTOFF,
                          GRANDFATHER_DEADLINE):
    """required: gate applies. accepted: current version on
    record. grandfathered: predates the gate, notice only."""
    with _connect(db_path) as conn:
        # Username binding: a deleted account id can be
        # reused, and the new account must not inherit the
        # old acceptance or requirement.
        required = conn.execute(
            "SELECT 1 FROM beta_acceptance_required"
            " WHERE user_id = ?"
            " AND (? IS NULL OR username = ?)",
            (user_id, username, username),
        ).fetchone() is not None
        row = conn.execute(
            "SELECT MAX(version) FROM beta_acceptances"
            " WHERE user_id = ?"
            " AND (? IS NULL OR username = ?)",
            (user_id, username, username),
        ).fetchone()
    accepted_version = row[0] if row else None
    accepted = bool(accepted_version is not None
                    and accepted_version >= BETA_TERMS_VERSION)
    post_cutoff = bool(created_at
                       and str(created_at)[:10]
                       >= BETA_GATE_CUTOFF)
    today = (now or _now()).date().isoformat() \
        if hasattr(now or _now(), "date") else str(now)[:10]
    past_deadline = today >= GRANDFATHER_DEADLINE
    from datetime import date as _date
    try:
        days_until = (_date.fromisoformat(GRANDFATHER_DEADLINE)
                      - _date.fromisoformat(today)).days
    except ValueError:
        days_until = None
    # Reminder escalation for grandfathered accounts: plain
    # notice, then firmer wording at 14, 7, and 1 days out.
    if past_deadline:
        reminder_level = "past"
    elif days_until is not None and days_until <= 1:
        reminder_level = "1"
    elif days_until is not None and days_until <= 7:
        reminder_level = "7"
    elif days_until is not None and days_until <= 14:
        reminder_level = "14"
    else:
        reminder_level = "notice"
    grandfathered = not required and not post_cutoff \
        and not accepted
    blocked = (required or post_cutoff
               or (grandfathered and past_deadline)) \
        and not accepted
    return {
        "required": required or post_cutoff,
        "accepted": accepted,
        "grandfathered": grandfathered,
        "blocked": blocked,
        "version": BETA_TERMS_VERSION,
        "deadline": GRANDFATHER_DEADLINE,
        "past_deadline": past_deadline,
        "days_until_deadline": days_until,
        "reminder_level": reminder_level,
        # Materiality: an older acceptance on record means
        # the terms changed since this account accepted.
        "previous_version": accepted_version,
        "terms_changed": bool(
            accepted_version is not None
            and accepted_version < BETA_TERMS_VERSION),
    }


def beta_acceptance_receipt(db_path, user_id, username=None,
                            *, BETA_TERMS_VERSION,
                            BETA_TERMS_ARCHIVE,
                            BETA_TERMS_LEGACY_HASHES,
                            _terms_hash):
    """Latest acceptance on record, disclosed fields only:
    version, date, method, short terms hash. Never the IP
    or user-agent hashes. None when nothing accepted."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT version, accepted_at, method, terms_hash"
            " FROM beta_acceptances WHERE user_id = ?"
            " AND (? IS NULL OR username = ?)"
            " ORDER BY version DESC LIMIT 1",
            (user_id, username, username),
        ).fetchone()
    if row is None:
        return None
    return {
        "version": row[0],
        "accepted_at": row[1],
        "accepted_date": str(row[1])[:10],
        "method": row[2] or "accept_page",
        "terms_hash_short": (row[3] or "")[:12],
        # Exact archived wording accepted, when that version
        # is archived; None for a version with no archive page
        # so the receipt never links somewhere wrong.
        "archive_url": ("/beta-terms/v%d" % row[0]
                        if row[0] in BETA_TERMS_ARCHIVE
                        else None),
        "current_version": BETA_TERMS_VERSION,
        # Changed if version moved or wording hash differs
        # from what was accepted (edit without a bump).
        "terms_changed": bool(
            row[0] < BETA_TERMS_VERSION
            or (row[3] and row[3] != _terms_hash()
                and row[3] not in BETA_TERMS_LEGACY_HASHES)),
    }


def _ip_hash():
    import edge
    ip = edge.client_ip() or ""
    secret = str(current_app.secret_key or "beta-accept")
    return hmac.new(
        secret.encode(), ("beta-accept:" + ip).encode(),
        hashlib.sha256).hexdigest()
