"""Webhook circuit breaker in-process mirror and constants.

Extracted verbatim from webhook_breaker_outcome.py
(track PV): the breaker constants, the in-process mirror
state, the mirror fallback used when the database cannot
be read, and the post-outcome mirror sync.
webhook_breaker_outcome re-exports every name here, so
existing callers are unchanged; patch this module for
the mirror path. The mirror dicts below are the same
objects webhook_breaker, webhook_guards, and monitor
re-export. The shared guard lock comes from
webhook_hourly, so breaker mirror state and hourly
counters stay under one lock.
"""

import time

from webhook_breaker_probe import _webhook_probe_until
from webhook_hourly import _webhook_guard_lock


# Hidden-cost guard (track CF): alert webhooks are outbound work a
# runaway alert loop could multiply. Hard hourly caps stop dispatch
# per dataset and across the app, and five consecutive failed
# deliveries open a per-dataset circuit breaker for fifteen minutes
# so a dead endpoint is not retried by every alert. Hourly cap
# state persists in the app database (track CL), like circuit
# breaker state (track CI), so a restart cannot refill the hourly
# budget or reopen a dead endpoint early; the in-process copies
# are only a fallback when the database cannot be read, and are
# keyed by database path so test databases stay isolated.
# Breaker failures decay (track CL): a failure older than one
# hour stops counting toward the consecutive threshold, so five
# failures spread over days no longer pause a healthy endpoint.
WEBHOOK_CIRCUIT_FAILURES = 5
WEBHOOK_CIRCUIT_OPEN_SECONDS = 900
WEBHOOK_CIRCUIT_DECAY_SECONDS = 3600
_webhook_failures = {}
_webhook_open_until = {}
_webhook_circuit_dbs = set()


def _note_outcome_mirror(db_path, dataset_id, result,
                         probe_claim=None, bypass=False):
    """Record an outcome in the in-process mirror when the
    persisted breaker state could not be written. Returns
    None when the caller must stop (the outcome was fully
    handled here, or a stale generation owns the breaker),
    otherwise (opened, failures) for the caller's mirror
    sync and open logging."""
    key = (str(db_path), dataset_id)
    opened = False
    failures = None
    with _webhook_guard_lock:
        mirror_claim = bool(
            probe_claim and probe_claim[0] == "mirror"
            and _webhook_probe_until.get(key)
            == probe_claim[1])
        if result.get("ok"):
            stale = bool(
                not bypass and not mirror_claim
                and (time.monotonic()
                     < _webhook_open_until.get(key, 0.0)
                     or (0 < _webhook_open_until.get(
                         key, 0.0)
                         <= time.monotonic()
                         and time.monotonic()
                         < _webhook_probe_until.get(
                             key, 0.0))))
            if stale:
                return None
            _webhook_failures.pop(key, None)
            _webhook_open_until.pop(key, None)
            _webhook_probe_until.pop(key, None)
            return None
        if _webhook_open_until.get(key, 0.0) > 0 and \
                time.monotonic() >= \
                _webhook_open_until[key] and \
                (bypass or mirror_claim):
            # Half-open probe failed with the
            # database unreadable: reopen in the
            # mirror for a full pause (track CN).
            _webhook_open_until[key] = (
                time.monotonic()
                + WEBHOOK_CIRCUIT_OPEN_SECONDS)
            _webhook_probe_until.pop(key, None)
            _webhook_failures.pop(key, None)
            opened = True
            failures = None
            count = None
        elif _webhook_open_until.get(key, 0.0) > 0 and \
                time.monotonic() >= \
                _webhook_open_until[key]:
            # Stale generation failure; successor
            # probe owns the mirror breaker.
            return None
        else:
            count, last = _webhook_failures.get(
                key, (0, 0.0))
        if count is not None:
            if last and time.monotonic() - last <= \
                    WEBHOOK_CIRCUIT_DECAY_SECONDS:
                failures = count + 1
            else:
                failures = 1
            if failures >= WEBHOOK_CIRCUIT_FAILURES:
                _webhook_open_until[key] = (
                    time.monotonic()
                    + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                _webhook_failures.pop(key, None)
                opened = True
            else:
                _webhook_failures[key] = (
                    failures, time.monotonic())
    return (opened, failures)


def _sync_outcome_mirror(db_path, key, result, opened,
                         failures):
    """Mirror every recorded outcome in-process so a later
    database read failure falls back to real state, not a
    reset."""
    with _webhook_guard_lock:
        _webhook_circuit_dbs.add(str(db_path))
        if result.get("ok"):
            _webhook_failures.pop(key, None)
            _webhook_open_until.pop(key, None)
            _webhook_probe_until.pop(key, None)
        elif opened:
            _webhook_failures.pop(key, None)
            _webhook_open_until[key] = (
                time.monotonic() + WEBHOOK_CIRCUIT_OPEN_SECONDS)
        elif failures is not None:
            _webhook_failures[key] = (
                failures, time.monotonic())
