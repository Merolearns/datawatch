"""Webhook circuit breaker failure outcome phase.

Extracted verbatim from webhook_breaker_outcome_record.py
(track VI): the failure half of _note_webhook_outcome,
with the already-paused and stale-generation refusals,
the half-open probe reopen, and the decayed failure
counting that opens the breaker at the threshold.
webhook_breaker_outcome_record binds the function here
and calls it at the exact original position, so every
existing caller is unchanged.

The leaf resolves every collaborator (the breaker
constants, the in-process mirror state, the shared
guard lock, the logger, and the time module) through
the webhook_breaker_outcome_record module object at
call time, so patching a name on
webhook_breaker_outcome_record governs this body
exactly as it governed the inline original; patch this
module for the failure body itself. Patch asymmetry:
rebinding _record_webhook_failure on this module does
not rebind the name webhook_breaker_outcome_record
imported at load time (zero existing patch sites on
the new name, grep-verified). The function returns
(handled, opened, failures): handled True means the
caller returns at once (this body already committed);
handled False means the caller commits and runs the
mirror sync with the returned opened and failures.
"""



def _record_webhook_failure(conn, db_path, dataset_id, key,
                            now, row, claim_matches, bypass):
    opened = False
    failures = None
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
        with _record_module._webhook_guard_lock:
            _record_module._webhook_failures.pop(key, None)
        return True, opened, failures
    if row and row[2] > 0 and \
            not (bypass or claim_matches):
        # Stale failure from an earlier
        # generation: a successor probe owns
        # the breaker now; do not reopen or
        # clear its claim.
        conn.commit()
        return True, opened, failures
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
            (now + _record_module.WEBHOOK_CIRCUIT_OPEN_SECONDS,
             now, dataset_id))
        conn.commit()
        opened = True
        with _record_module._webhook_guard_lock:
            _record_module._webhook_circuit_dbs.add(
                str(db_path))
            _record_module._webhook_failures.pop(key, None)
            _record_module._webhook_probe_until.pop(key, None)
            _record_module._webhook_open_until[key] = (
                _record_module.time.monotonic()
                + _record_module.WEBHOOK_CIRCUIT_OPEN_SECONDS)
        _record_module.logger.warning(
            "event=webhook_circuit_open "
            "dataset_id=%s seconds=%s",
            dataset_id,
            _record_module.WEBHOOK_CIRCUIT_OPEN_SECONDS)
        return True, opened, failures
    # Decay (track CL): only failures inside
    # the last hour count as consecutive. A
    # stored count with no failure time
    # (pre-decay row) decays the same way.
    if row and row[1] and now - row[1] <= \
            _record_module.WEBHOOK_CIRCUIT_DECAY_SECONDS:
        failures = row[0] + 1
    else:
        failures = 1
    if failures >= _record_module.WEBHOOK_CIRCUIT_FAILURES:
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
             now + _record_module.WEBHOOK_CIRCUIT_OPEN_SECONDS,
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

    return False, opened, failures


# Resolved at call time through the resident module so
# its patch surface governs this body; imported at the
# bottom, after the function is defined, so both import
# orders load cleanly.
import webhook_breaker_outcome_record as _record_module
