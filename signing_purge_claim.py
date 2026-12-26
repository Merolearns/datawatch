"""Webhook signing purge ownership claim (track TR).

Extracted from signing_purge_meta.py: the purge run
ownership claim recorder, which persists the run
start record in its own transaction before any batch
work and refuses while another run owns the record
with a fresh heartbeat. signing_purge_meta re-exports
the name so existing callers are unchanged, and the
identity chain holds at every hop (leaf is
signing_purge_meta is signing_purge is signing is
store). Patch target for the claim body is this
module; the collaborators and the interrupted
threshold stay on signing_purge_meta, the canonical
module, and this leaf resolves _ensure_signing_purge_meta,
_signing_moment, and SIGNING_PURGE_INTERRUPTED_SECONDS
through the signing_purge_meta module object at call
time, so patching them there governs the claim
exactly as before the move. Patching the name on
signing_purge_meta replaces only that facade binding
and does not reach callers who resolved the leaf
binding. The moved function pickles under this
module's path, which did not exist before the move;
old-path pickles resolve through the
signing_purge_meta re-export, and no persisted
function pickles are known in the app. Leaf
dependencies: the standard library, plus
signing_purge_meta imported after the function
definition below.
"""

import secrets


def _record_signing_purge_start(conn, moment, retry):
    # Persisted in its own transaction before any
    # batch work (track DL), so a crash after some
    # batches commit still leaves a partial record
    # instead of looking like the purge never ran.
    # The start is an ownership claim (track DL
    # review): a run whose heartbeat is fresh owns
    # the record, and a second purge (daily, retry,
    # another replica, a restart) refuses instead
    # of overwriting its counters. Only the owning
    # token may write progress or completion. A
    # retry increments the retry count atomically
    # in this claim, before any batch work, and
    # keeps the cumulative batches/purged of the
    # logical run. A fresh run resets retries only
    # once per scheduled date, so a restart or a
    # repeated daily fire cannot reset the bound.
    # Returns (token, base_batches, base_purged),
    # or None when another run owns the record.
    _signing_purge_meta_module._ensure_signing_purge_meta(
        conn)
    row = conn.execute(
        "SELECT * FROM signing_overlap_purge_meta"
        " WHERE id = 1").fetchone()
    row = dict(row) if row is not None else {}
    if row.get("run_started_at"):
        heartbeat = row.get("run_progress_at") \
            or row["run_started_at"]
        try:
            age = (moment - _signing_purge_meta_module
                   ._signing_moment(
                       heartbeat)).total_seconds()
        except (TypeError, ValueError):
            age = None
        if age is not None and age <= \
                _signing_purge_meta_module \
                .SIGNING_PURGE_INTERRUPTED_SECONDS:
            return None
    today = moment.date().isoformat()
    if retry:
        retries = (row.get("run_retries") or 0) + 1
        base_batches = row.get("run_batches") or 0
        base_purged = row.get("run_purged") or 0
        reset_date = row.get("run_reset_date")
        interrupted_at = row.get("run_started_at")
        interrupted_purged = base_purged
    else:
        retries = (0 if row.get("run_reset_date")
                   != today
                   else row.get("run_retries") or 0)
        base_batches = 0
        base_purged = 0
        reset_date = today
        interrupted_at = row.get(
            "last_interrupted_at")
        interrupted_purged = row.get(
            "last_interrupted_purged")
    token = secrets.token_hex(8)
    conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at,"
        "  run_reset_date, last_interrupted_at,"
        "  last_interrupted_purged)"
        " VALUES (1, '', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " run_started_at = excluded.run_started_at,"
        " run_batches = excluded.run_batches,"
        " run_purged = excluded.run_purged,"
        " run_retries = excluded.run_retries,"
        " run_token = excluded.run_token,"
        " run_progress_at = excluded.run_progress_at,"
        " run_reset_date = excluded.run_reset_date,"
        " last_interrupted_at ="
        "  excluded.last_interrupted_at,"
        " last_interrupted_purged ="
        "  excluded.last_interrupted_purged",
        (moment.isoformat(), base_batches,
         base_purged, retries, token,
         moment.isoformat(), reset_date,
         interrupted_at, interrupted_purged))
    return token, base_batches, base_purged


# Imported after the function definition on purpose:
# the collaborators live on signing_purge_meta, which
# imports this leaf, so the leaf resolves them through
# the signing_purge_meta module object at call time.
# Do not move this import.
import signing_purge_meta as _signing_purge_meta_module
