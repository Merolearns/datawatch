"""Webhook circuit breaker outcome recording body.

Extracted verbatim from webhook_breaker_outcome.py
(track RQ): the single _note_webhook_outcome function,
with failure counting and decay, half-open probe
generation checks, and reopening after a failed probe.
webhook_breaker_outcome re-exports the function, so
every existing caller is unchanged; patch this module
for the outcome body. The failure half of the body
(already-paused and stale-generation refusals, the
half-open probe reopen, and decayed failure counting)
now lives in webhook_breaker_failure (track VI) and is
bound below; that leaf resolves the constants, the
mirror state, the guard lock, the logger, and the time
module through this module at call time, so patching a
name here governs the failure body exactly as before;
patch webhook_breaker_failure for the failure body
itself. The success half of the body (the
stale-generation refusal and the row clear) now lives
in webhook_breaker_success (track VL) and is bound
below; that leaf reads no module collaborator, so no
patch surface here governs it; patch
webhook_breaker_success for the success body itself.
The breaker constants, the
in-process mirror state, and the mirror outcome helpers
are bound here from webhook_breaker_mirror, their
canonical home (track PV), as the same objects
webhook_breaker_outcome re-exports. Patch asymmetry:
rebinding a constant or a mirror helper on
webhook_breaker_outcome no longer reaches this body
(patch this module instead); zero existing patch sites,
grep-verified.
"""

import logging
import sqlite3
import time

from webhook_breaker_probe import (  # noqa: F401
    _circuit_conn, _webhook_probe_until)
from webhook_hourly import _webhook_guard_lock  # noqa: F401

logger = logging.getLogger("webhook_guards")


# The breaker constants, the in-process mirror state,
# and the mirror outcome helpers live in
# webhook_breaker_mirror (track PV); bound here as the
# same objects webhook_breaker_outcome re-exports.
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


# Track VI webhook breaker split: the failure half of
# the outcome body lives in a leaf module; bound here so
# the call site is unchanged. The leaf resolves the
# constants, mirror state, guard lock, logger, and time
# module through this module at call time, so the patch
# surface above governs it exactly as before.
from webhook_breaker_failure import (  # noqa: F401
    _record_webhook_failure)


# Track VL webhook breaker split: the success half of
# the outcome body (the stale-generation refusal and
# the row clear) lives in a leaf module; bound here so
# the call site is unchanged. The leaf reads no module
# collaborator, so nothing here governs it; patch
# webhook_breaker_success for the success body itself.
from webhook_breaker_success import (  # noqa: F401
    _record_webhook_success)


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
                if _record_webhook_success(
                        conn, dataset_id, now, row,
                        claim_matches, bypass):
                    return
            else:
                handled, opened, failures = (
                    _record_webhook_failure(
                        conn, db_path, dataset_id, key,
                        now, row, claim_matches, bypass))
                if handled:
                    return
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
