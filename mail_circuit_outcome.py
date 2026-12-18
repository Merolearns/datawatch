"""Mail circuit outcome recording (track KR).

Extracted verbatim from mail_circuit.py: recording a
send outcome against the persisted breaker and the
in-process mirror (failure counting with decay,
half-open probe generation checks, reopening after a
failed probe). The CIRCUIT_* constants, shared guard
state, and breaker connection live in
mail_guard_state.py; probe claim release lives in
mail_circuit_probe.py. mail_circuit re-exports
_record_outcome and mailer re-exports it from there,
so existing callers are unchanged.
mail_circuit_outcome is canonical for patching
_record_outcome and its dependencies for outcome
behavior.
"""

import logging
import sqlite3
import time

from mail_circuit_probe import _release_probe
from mail_guard_state import (
    CIRCUIT_DECAY_SECONDS,
    CIRCUIT_FAILURES,
    CIRCUIT_OPEN_SECONDS,
    _circuit_conn,
    _guard,
    _guard_lock,
)

logger = logging.getLogger("mailer")


def _record_outcome(ok, count_failure=True, probe_claim=None):
    """Record a send outcome. Only provider failures count
    toward the breaker: a permanent recipient error (most
    4xx) must not pause all mail, and on a probe it
    releases the claim because the provider answered, so
    the next send probes again (track CP). A probe
    outcome closes or reopens only its own generation; a
    stale outcome cannot steal a successor probe."""
    if not ok and not count_failure:
        _release_probe(probe_claim)
        return
    opened = False
    persisted = False
    failures = None
    stale = False
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                now = time.time()
                row = conn.execute(
                    "SELECT failures, last_failure_at, "
                    "open_until, probe_until "
                    "FROM mail_circuit WHERE id = 1"
                ).fetchone()
                claim_matches = bool(
                    probe_claim and row and (
                        (probe_claim[0] == "db"
                         and row[3] == probe_claim[1])
                        or (probe_claim[0] == "mirror"
                            and not row[3])))
                if ok:
                    stale = bool(
                        row and not claim_matches
                        and (row[2] > now
                             or (row[2] > 0
                                 and row[3] > now)))
                    if not stale:
                        conn.execute(
                            "DELETE FROM mail_circuit "
                            "WHERE id = 1")
                elif row and row[2] > now:
                    # Already paused: an in-flight send
                    # failing now must not extend the
                    # pause or count toward reopening.
                    conn.execute(
                        "UPDATE mail_circuit SET "
                        "last_failure_at = ? WHERE id = 1",
                        (now,))
                    failures = 0
                elif row and row[2] > 0 and not claim_matches:
                    # Stale failure from an earlier
                    # generation: a successor probe owns
                    # the breaker now.
                    stale = True
                elif row and row[2] > 0:
                    # Probe failed: reopen a full pause
                    # instead of counting one failure and
                    # letting the next send straight
                    # through.
                    conn.execute(
                        "UPDATE mail_circuit SET "
                        "failures = 0, open_until = ?, "
                        "probe_until = 0, "
                        "last_failure_at = ? WHERE id = 1",
                        (now + CIRCUIT_OPEN_SECONDS, now))
                    opened = True
                else:
                    # Decay (track CL): only failures
                    # inside the last hour count as
                    # consecutive.
                    if row and row[1] and \
                            now - row[1] <= \
                            CIRCUIT_DECAY_SECONDS:
                        failures = row[0] + 1
                    else:
                        failures = 1
                    if failures >= CIRCUIT_FAILURES:
                        conn.execute(
                            "INSERT INTO mail_circuit "
                            "(id, failures, open_until, "
                            "last_failure_at, probe_until) "
                            "VALUES (1, 0, ?, ?, 0) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "failures = 0, "
                            "open_until = "
                            "excluded.open_until, "
                            "last_failure_at = "
                            "excluded.last_failure_at, "
                            "probe_until = 0",
                            (now + CIRCUIT_OPEN_SECONDS,
                             now))
                        opened = True
                    else:
                        conn.execute(
                            "INSERT INTO mail_circuit "
                            "(id, failures, open_until, "
                            "last_failure_at, probe_until) "
                            "VALUES (1, ?, 0, ?, 0) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "failures = excluded.failures, "
                            "open_until = 0, "
                            "last_failure_at = "
                            "excluded.last_failure_at, "
                            "probe_until = 0",
                            (failures, now))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=mail_circuit_persist_failed error_type=%s",
            type(exc).__name__)
    with _guard_lock:
        # Mirror every outcome in-process so a later
        # database read failure falls back to real
        # state, not a reset. A stale outcome mirrors
        # nothing: the successor generation stands.
        if stale:
            pass
        elif ok:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
        elif opened:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = (
                time.monotonic() + CIRCUIT_OPEN_SECONDS)
            _guard["last_failure_at"] = time.monotonic()
            _guard["probe_until"] = 0.0
        elif failures is not None:
            _guard["consecutive_failures"] = failures
            _guard["last_failure_at"] = time.monotonic()
            if probe_claim:
                _guard["probe_until"] = 0.0
        elif not persisted:
            now_mono = time.monotonic()
            if _guard["open_until"] > now_mono:
                _guard["last_failure_at"] = now_mono
            elif _guard["open_until"] > 0 and \
                    not probe_claim:
                pass  # stale mirror generation
            elif _guard["open_until"] > 0:
                _guard["open_until"] = (
                    now_mono + CIRCUIT_OPEN_SECONDS)
                _guard["consecutive_failures"] = 0
                _guard["probe_until"] = 0.0
                _guard["last_failure_at"] = now_mono
                opened = True
            else:
                last = _guard.get("last_failure_at", 0.0)
                if not last or now_mono - last > \
                        CIRCUIT_DECAY_SECONDS:
                    _guard["consecutive_failures"] = 0
                _guard["consecutive_failures"] += 1
                _guard["last_failure_at"] = now_mono
                if _guard["consecutive_failures"] >= \
                        CIRCUIT_FAILURES:
                    _guard["open_until"] = (
                        now_mono + CIRCUIT_OPEN_SECONDS)
                    _guard["consecutive_failures"] = 0
                    opened = True
    if opened:
        logger.warning(
            "event=mail_circuit_open seconds=%s",
            CIRCUIT_OPEN_SECONDS,
        )
