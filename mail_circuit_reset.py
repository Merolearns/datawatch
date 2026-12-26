"""Mail circuit breaker operator reset (track TK).

Extracted verbatim from mail_circuit.py: the operator
reset of the persisted breaker and its in-process
mirror, with the audit row written in the same
transaction as the reset. The state read and the
breaker connection resolve through the mail_circuit
module object at call time, so patching
mail_circuit.circuit_state or mail_circuit._circuit_conn
governs the reset exactly as before the move; the
shared guard state binds from mail_guard_state
directly (the identical objects mail_circuit
re-exports). Every other global the body reads is a
module object (json, sqlite3, timeutil) bound
identically in both modules, or the logger, which is
the same getLogger("mailer") object. A repo-wide
grep proves zero rebinding or patch sites for any of
those names, or for reset_circuit itself, through
the mail_circuit or mailer namespaces; the only
patch on an involved name anywhere is one consumer
patching mailer.circuit_state for its own call path,
which is unaffected. Patch mail_circuit_reset for
the reset body itself; patching
mail_circuit.reset_circuit or mailer.reset_circuit
replaces only that facade binding and does not reach
callers who resolved the leaf binding, and patching
the leaf attribute does not rebind either facade
(pinned per entry point). The moved function
pickles under the mail_circuit_reset path, which
did not exist before; old-path pickles resolve
through the mail_circuit re-export to this identical
object (pinned), while a new-path pickle would not
unpickle on a pre-TK rollback build. No persisted
function pickles are known in the app.
importlib.reload of this leaf or of mail_circuit is
unsupported: the leaf holds the mail_circuit module
object it bound at import, and a reload would split
the patch points (grep-verified: zero reload call
sites for these modules anywhere in the repo).
"""

import json
import logging
import sqlite3

import timeutil
from mail_guard_state import _guard, _guard_lock

logger = logging.getLogger("mailer")


def reset_circuit(actor_user_id=None):
    """Operator reset of the mail breaker (track CL).

    Clears the persisted breaker and the in-process
    mirror so sending can resume once the provider
    problem is fixed, instead of waiting out the pause.
    The daily cap still stops volume, so a reset cannot
    run up a bill: failed attempts reserve cap allowance
    before the network call and are never refunded.
    Only an open breaker resets; a closed breaker's
    failure count decays on its own. Audited with the
    actor, whether the breaker was open, and the prior
    failure count and resume time, never any address
    or secret. Returns True when the breaker had been
    open.
    """
    state = _mail_circuit.circuit_state()
    # A running probe counts as open for reset: the
    # operator decision wins, and the late probe
    # outcome then belongs to a dead generation.
    was_open = state["open"] or state.get("probe")
    persisted = None
    try:
        conn = _mail_circuit._circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if was_open:
                    # Only an open breaker resets. Clearing
                    # a closed breaker's failure count on
                    # demand would let repeated resets at
                    # four failures defeat the pause; the
                    # count decays on its own within the
                    # hour.
                    conn.execute(
                        "DELETE FROM mail_circuit "
                        "WHERE id = 1")
                # Same audit_log shape store.py writes;
                # the mailer owns its guard tables in the
                # app database, so the audit row lands in
                # the same transaction as the reset.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS audit_log ("
                    "id INTEGER PRIMARY KEY, "
                    "actor_user_id INTEGER, "
                    "workspace_id INTEGER, "
                    "dataset_id INTEGER, "
                    "event_type TEXT NOT NULL, "
                    "summary TEXT NOT NULL, "
                    "metadata_json TEXT NOT NULL, "
                    "created_at TEXT NOT NULL)")
                conn.execute(
                    "INSERT INTO audit_log (actor_user_id, "
                    "workspace_id, dataset_id, event_type, "
                    "summary, metadata_json, created_at) "
                    "VALUES (?, NULL, NULL, "
                    "'mail_circuit_reset', "
                    "'Operator reset the mail circuit "
                    "breaker', ?, ?)",
                    (actor_user_id,
                     json.dumps(
                         {"was_open": was_open,
                          "failures_before":
                              state["failures"],
                          "resume_before": state["resume"]},
                         sort_keys=True),
                     timeutil.utc_now().isoformat()))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except (sqlite3.Error, TypeError, ValueError) as exc:  # json.dumps inside try
        persisted = False
        logger.warning(
            "event=mail_circuit_reset_failed error_type=%s",
            type(exc).__name__)
    if was_open and persisted is not False:
        # Clear the mirror only after the reset and its
        # audit row commit, or when no database is
        # configured and the mirror is the only state.
        # If the transaction failed, the persisted
        # breaker is authoritative and still blocks.
        with _guard_lock:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
    logger.info(
        "event=mail_circuit_reset was_open=%s persisted=%s",
        was_open, persisted)
    return was_open


# Call-time resolution of the resident module (do not
# move above the function definitions): mail_circuit
# imports this leaf for its re-export while it is
# still initializing, so the leaf binds the module
# object here and reads circuit_state and
# _circuit_conn from it when the reset runs.
import mail_circuit as _mail_circuit  # noqa: E402,F401
