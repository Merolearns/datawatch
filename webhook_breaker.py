"""Webhook circuit breaker and half-open probe.

Extracted verbatim from webhook_guards.py (track HK).
webhook_guards re-exports every name here, so existing
callers are unchanged. Persisted state and the half-open
probe claim live in webhook_breaker_probe (track IY) and
are re-exported below; patch that module for those paths.
Outcome recording lives in webhook_breaker_outcome
(track KT); patch that module for the outcome path. The
resume and reset code here calls _circuit_conn through
the re-export binding, so patch
webhook_breaker._circuit_conn for those paths. The
shared guard lock comes from webhook_hourly, so breaker
mirror state and hourly counters stay under one lock.
"""

import logging
import sqlite3
import time

import timeutil
from webhook_hourly import _webhook_guard_lock

logger = logging.getLogger("webhook_guards")


# Track IY webhook breaker split: persisted state and the
# half-open probe claim live in a leaf module; re-exported
# here so every existing caller is unchanged. The probe
# mirror dict is the same object in both modules.
import webhook_breaker_probe as _webhook_breaker_probe_module

WEBHOOK_CIRCUIT_PROBE_SECONDS = (
    _webhook_breaker_probe_module.WEBHOOK_CIRCUIT_PROBE_SECONDS)
_webhook_probe_until = (
    _webhook_breaker_probe_module._webhook_probe_until)
_circuit_conn = _webhook_breaker_probe_module._circuit_conn
_circuit_state_persisted = (
    _webhook_breaker_probe_module._circuit_state_persisted)
_claim_probe_persisted = (
    _webhook_breaker_probe_module._claim_probe_persisted)
_release_probe_persisted = (
    _webhook_breaker_probe_module._release_probe_persisted)
_renew_probe_claim = (
    _webhook_breaker_probe_module._renew_probe_claim)


# Track KT webhook breaker split: outcome recording, its
# constants, and the mirror state live in a leaf module;
# re-exported here so every existing caller is unchanged.
# The mirror dicts are the same objects in both modules.
import webhook_breaker_outcome as _webhook_breaker_outcome_module

WEBHOOK_CIRCUIT_FAILURES = (
    _webhook_breaker_outcome_module.WEBHOOK_CIRCUIT_FAILURES)
WEBHOOK_CIRCUIT_OPEN_SECONDS = (
    _webhook_breaker_outcome_module.WEBHOOK_CIRCUIT_OPEN_SECONDS)
WEBHOOK_CIRCUIT_DECAY_SECONDS = (
    _webhook_breaker_outcome_module.WEBHOOK_CIRCUIT_DECAY_SECONDS)
_webhook_failures = _webhook_breaker_outcome_module._webhook_failures
_webhook_open_until = (
    _webhook_breaker_outcome_module._webhook_open_until)
_webhook_circuit_dbs = (
    _webhook_breaker_outcome_module._webhook_circuit_dbs)
_note_webhook_outcome = (
    _webhook_breaker_outcome_module._note_webhook_outcome)


def webhook_circuit_resume(db_path, dataset_id):
    """ISO UTC time the dataset's webhook pause ends, or None.

    Reads the persisted breaker first; when the database is
    unreadable, falls back to the in-process mirror so the
    dataset page still names a resume time.
    """
    import datetime

    try:
        conn = _circuit_conn(db_path)
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?", (dataset_id,)).fetchone()
            conn.commit()
        finally:
            conn.close()
        if row and row[0] > time.time():
            return datetime.datetime.fromtimestamp(
                row[0], datetime.timezone.utc).isoformat()
        if row:
            return None
    except sqlite3.Error:
        pass
    with _webhook_guard_lock:
        until = _webhook_open_until.get(
            (str(db_path), dataset_id), 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        return None
    return (
        timeutil.utc_now()
        + datetime.timedelta(seconds=remaining)).isoformat()


def webhook_circuit_probe_until(db_path, dataset_id):
    """ISO UTC time the half-open probe claim ends, or
    None when no probe is in flight (track CN). Separate
    from the pause resume time so the dataset page can
    say a recovery test is running instead of implying
    sending resumes at that time."""
    import datetime

    state = _circuit_state_persisted(db_path, dataset_id)
    if state is not None:
        open_until, probe_until = state
        if open_until > 0 and open_until <= time.time() \
                and probe_until > time.time():
            return datetime.datetime.fromtimestamp(
                probe_until,
                datetime.timezone.utc).isoformat()
        return None
    with _webhook_guard_lock:
        until = _webhook_probe_until.get(
            (str(db_path), dataset_id), 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        return None
    return (
        timeutil.utc_now()
        + datetime.timedelta(seconds=remaining)).isoformat()


def reset_webhook_circuit(db_path, dataset_id):
    """Clear one dataset's breaker, e.g. after its webhook URL
    changes: a new endpoint must not inherit the old one's
    pause."""
    with _webhook_guard_lock:
        _webhook_failures.pop((str(db_path), dataset_id), None)
        _webhook_open_until.pop((str(db_path), dataset_id), None)
        _webhook_probe_until.pop((str(db_path), dataset_id), None)
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute(
                "DELETE FROM webhook_circuit WHERE dataset_id = ?",
                (dataset_id,))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=webhook_circuit_reset_failed error_type=%s",
            type(exc).__name__)
