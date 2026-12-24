"""Webhook circuit breaker outcome recording.

Extracted verbatim from webhook_breaker.py (track KT):
failure counting with decay, half-open probe generation
checks, and reopening after a failed probe.
webhook_breaker re-exports every name here, so existing
callers are unchanged; patch this module for the outcome
path. The breaker constants, the in-process mirror state,
the mirror fallback, and the post-outcome mirror sync
live in webhook_breaker_mirror (track PV) and are
re-exported below; patch that module for the mirror
path. The mirror dicts are the same objects
webhook_breaker, webhook_guards, and monitor re-export.
The shared guard lock comes from webhook_hourly, so
breaker mirror state and hourly counters stay under one
lock.
"""

import logging
import sqlite3
import time

from webhook_breaker_probe import _circuit_conn, _webhook_probe_until
from webhook_hourly import _webhook_guard_lock

logger = logging.getLogger("webhook_guards")


# Track PV webhook breaker split: the breaker constants,
# the in-process mirror state, the mirror fallback, and
# the post-outcome mirror sync live in a leaf module;
# re-exported here so every existing caller is unchanged.
# The mirror dicts are the same objects in both modules.
import webhook_breaker_mirror as _webhook_breaker_mirror_module

WEBHOOK_CIRCUIT_FAILURES = (
    _webhook_breaker_mirror_module.WEBHOOK_CIRCUIT_FAILURES)
WEBHOOK_CIRCUIT_OPEN_SECONDS = (
    _webhook_breaker_mirror_module.WEBHOOK_CIRCUIT_OPEN_SECONDS)
WEBHOOK_CIRCUIT_DECAY_SECONDS = (
    _webhook_breaker_mirror_module.WEBHOOK_CIRCUIT_DECAY_SECONDS)
_webhook_failures = _webhook_breaker_mirror_module._webhook_failures
_webhook_open_until = (
    _webhook_breaker_mirror_module._webhook_open_until)
_webhook_circuit_dbs = (
    _webhook_breaker_mirror_module._webhook_circuit_dbs)
_note_outcome_mirror = (
    _webhook_breaker_mirror_module._note_outcome_mirror)
_sync_outcome_mirror = (
    _webhook_breaker_mirror_module._sync_outcome_mirror)


def _note_webhook_outcome(db_path, dataset_id, result,
                          probe_claim=None, bypass=False):
    if not isinstance(result, dict):
        return
    key = (str(db_path), dataset_id)
    opened = False
    failures = None
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                "SELECT failures, last_failure_at, "
                "open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?",
                (dataset_id,)).fetchone()
            # Generation binding (track CN review): an
            # outcome closes or reopens the breaker only
            # for the probe generation that admitted it,
            # or a privileged test send. A stale queued
            # outcome must not steal a successor probe.
            claim_matches = bool(
                probe_claim and row and (
                    (probe_claim[0] == "db"
                     and row[3] == probe_claim[1])
                    or (probe_claim[0] == "mirror"
                        and not row[3])))
            if result.get("ok"):
                stale = bool(
                    row and not bypass
                    and not claim_matches
                    and (row[2] > now
                         or (row[2] > 0 and row[3] > now)))
                if not stale:
                    conn.execute(
                        "DELETE FROM webhook_circuit "
                        "WHERE dataset_id = ?", (dataset_id,))
                else:
                    conn.commit()
                    return
            else:
                if row and row[2] > now:
                    # Already paused: a queued delivery
                    # failing now must not extend the
                    # pause or count toward reopening.
                    # Admission already stops new work;
                    # the pause ends at the named time.
                    conn.execute(
                        "UPDATE webhook_circuit SET "
                        "last_failure_at = ? "
                        "WHERE dataset_id = ?",
                        (now, dataset_id))
                    conn.commit()
                    with _webhook_guard_lock:
                        _webhook_failures.pop(key, None)
                    return
                if row and row[2] > 0 and \
                        not (bypass or claim_matches):
                    # Stale failure from an earlier
                    # generation: a successor probe owns
                    # the breaker now; do not reopen or
                    # clear its claim.
                    conn.commit()
                    return
                if row and row[2] > 0:
                    # Half-open probe failed (track CN):
                    # the pause had expired and this
                    # delivery was proving the endpoint.
                    # Reopen for a full pause instead of
                    # counting one failure and letting
                    # the next alert straight through.
                    conn.execute(
                        "UPDATE webhook_circuit SET "
                        "failures = 0, open_until = ?, "
                        "probe_until = 0, "
                        "last_failure_at = ? "
                        "WHERE dataset_id = ?",
                        (now + WEBHOOK_CIRCUIT_OPEN_SECONDS,
                         now, dataset_id))
                    conn.commit()
                    opened = True
                    with _webhook_guard_lock:
                        _webhook_circuit_dbs.add(
                            str(db_path))
                        _webhook_failures.pop(key, None)
                        _webhook_probe_until.pop(key, None)
                        _webhook_open_until[key] = (
                            time.monotonic()
                            + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    logger.warning(
                        "event=webhook_circuit_open "
                        "dataset_id=%s seconds=%s",
                        dataset_id,
                        WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    return
                # Decay (track CL): only failures inside
                # the last hour count as consecutive. A
                # stored count with no failure time
                # (pre-decay row) decays the same way.
                if row and row[1] and now - row[1] <= \
                        WEBHOOK_CIRCUIT_DECAY_SECONDS:
                    failures = row[0] + 1
                else:
                    failures = 1
                if failures >= WEBHOOK_CIRCUIT_FAILURES:
                    conn.execute(
                        "INSERT INTO webhook_circuit "
                        "(dataset_id, failures, open_until, "
                        "last_failure_at) "
                        "VALUES (?, 0, ?, ?) "
                        "ON CONFLICT(dataset_id) "
                        "DO UPDATE SET failures = 0, "
                        "open_until = excluded.open_until, "
                        "probe_until = 0, "
                        "last_failure_at = "
                        "excluded.last_failure_at",
                        (dataset_id,
                         now + WEBHOOK_CIRCUIT_OPEN_SECONDS,
                         now))
                    opened = True
                else:
                    conn.execute(
                        "INSERT INTO webhook_circuit "
                        "(dataset_id, failures, open_until, "
                        "last_failure_at) "
                        "VALUES (?, ?, 0, ?) "
                        "ON CONFLICT(dataset_id) "
                        "DO UPDATE SET "
                        "failures = excluded.failures, "
                        "last_failure_at = "
                        "excluded.last_failure_at",
                        (dataset_id, failures, now))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=webhook_circuit_persist_failed error_type=%s",
            type(exc).__name__)
        mirrored = _note_outcome_mirror(
            db_path, dataset_id, result,
            probe_claim=probe_claim, bypass=bypass)
        if mirrored is None:
            return
        opened, failures = mirrored
    _sync_outcome_mirror(db_path, key, result, opened, failures)
    if opened:
        logger.warning(
            "event=webhook_circuit_open dataset_id=%s seconds=%s",
            dataset_id, WEBHOOK_CIRCUIT_OPEN_SECONDS)
