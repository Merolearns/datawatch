"""Mail circuit probe admission (track IU).

Extracted verbatim from mail_circuit.py: persisted
breaker state reads, half-open probe claims and
release, send admission, and the dispatch peek.
mail_circuit re-exports every name here so existing
callers are unchanged. Patch this module (not
mail_circuit or mailer) for probe-admission behavior:
leaf-internal calls resolve _circuit_conn,
CIRCUIT_PROBE_SECONDS, the shared guard dict, and
the guard lock through this module. The guard dict
and lock are the identical shared objects from
mail_guard_state. One exception: the resident
outcome code in mail_circuit calls _release_probe
through its mail_circuit binding, so patch
mail_circuit._release_probe for that path.
"""

import sqlite3
import time

from mail_guard_state import (
    CIRCUIT_PROBE_SECONDS,
    _circuit_conn,
    _guard,
    _guard_lock,
)


def _circuit_state_persisted():
    """(open_until, probe_until) from the database,
    (0, 0) when no row exists, None when unavailable."""
    try:
        conn = _circuit_conn()
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM mail_circuit WHERE id = 1").fetchone()
            conn.commit()
            if not row:
                return (0.0, 0.0)
            return (row[0] or 0.0, row[1] or 0.0)
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _claim_probe_persisted():
    """Atomically claim the half-open probe slot after a
    pause expires. Returns the claim expiry, or None
    when another send already holds the probe."""
    now = time.time()
    claim_until = now + CIRCUIT_PROBE_SECONDS
    try:
        conn = _circuit_conn()
        if conn is None:
            return None
        try:
            cur = conn.execute(
                "UPDATE mail_circuit SET probe_until = ? "
                "WHERE id = 1 AND open_until > 0 "
                "AND open_until <= ? AND probe_until <= ?",
                (claim_until, now, now))
            conn.commit()
            return claim_until if cur.rowcount else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _release_probe(probe_claim):
    """Give back a probe claim this send took but did
    not use (cap stopped it, or a permanent recipient
    error proved the provider answered), exact-value
    so a successor claim is never cleared."""
    if not probe_claim:
        return
    if probe_claim[0] == "db":
        try:
            conn = _circuit_conn()
            if conn is not None:
                try:
                    conn.execute(
                        "UPDATE mail_circuit "
                        "SET probe_until = 0 WHERE id = 1 "
                        "AND probe_until = ?",
                        (probe_claim[1],))
                    conn.commit()
                finally:
                    conn.close()
        except sqlite3.Error:
            pass
    with _guard_lock:
        mirror = (probe_claim[2]
                  if len(probe_claim) > 2
                  else probe_claim[1])
        if _guard["probe_until"] == mirror:
            _guard["probe_until"] = 0.0


def _circuit_admit():
    """Reserve sending past the breaker. Returns
    (stop reason or None, probe claim or None); the
    claim binds the outcome to the breaker generation
    that admitted it, so a stale outcome cannot close
    or reopen a successor probe (track CP)."""
    now = time.monotonic()
    wall = time.time()
    state = _circuit_state_persisted()
    if state is not None:
        open_until, probe_until = state
        with _guard_lock:
            mirror_open = _guard["open_until"]
            mirror_probe = _guard["probe_until"]
            if open_until > wall:
                _guard["open_until"] = (
                    now + (open_until - wall))
            if probe_until > wall:
                _guard["probe_until"] = (
                    now + (probe_until - wall))
        if open_until > wall or (
                open_until == 0 and now < mirror_open):
            return ("circuit_open", None)
        if open_until > 0:
            if probe_until > wall or (
                    probe_until == 0
                    and now < mirror_probe):
                return ("circuit_open", None)
            claim = _claim_probe_persisted()
            if claim is None:
                return ("circuit_open", None)
            with _guard_lock:
                _guard["probe_until"] = (
                    now + CIRCUIT_PROBE_SECONDS)
                mirror = _guard["probe_until"]
            return (None, ("db", claim, mirror, open_until))
        if mirror_open > 0:
            # Expired pause exists only in the mirror
            # (database was down when it opened).
            if now < mirror_probe:
                return ("circuit_open", None)
            with _guard_lock:
                _guard["probe_until"] = (
                    now + CIRCUIT_PROBE_SECONDS)
                claim = _guard["probe_until"]
            return (None, ("mirror", claim, claim,
                           mirror_open))
        return (None, None)
    with _guard_lock:
        if now < _guard["open_until"]:
            return ("circuit_open", None)
        if _guard["open_until"] > 0:
            if now < _guard["probe_until"]:
                return ("circuit_open", None)
            _guard["probe_until"] = (
                now + CIRCUIT_PROBE_SECONDS)
            return (None, ("mirror", _guard["probe_until"],
                           _guard["probe_until"],
                           _guard["open_until"]))
    return (None, None)


def _circuit_blocked():
    """Peek for dispatch: True while paused or while a
    probe send is unresolved. An expired pause with no
    probe claimed does not block queueing; the worker
    claims the probe when it actually sends."""
    state = _circuit_state_persisted()
    wall = time.time()
    now = time.monotonic()
    if state is not None:
        open_until, probe_until = state
        if open_until > wall or probe_until > wall:
            return True
        if open_until > 0:
            with _guard_lock:
                return now < _guard["probe_until"]
    with _guard_lock:
        return (now < _guard["open_until"]
                or now < _guard["probe_until"])

