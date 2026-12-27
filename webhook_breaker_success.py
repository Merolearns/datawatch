"""Webhook circuit breaker success outcome phase.

Extracted verbatim from webhook_breaker_outcome_record.py
(track VL): the success half of _note_webhook_outcome,
with the stale-generation refusal (a success admitted by
an older probe generation must not clear a successor's
pause or probe claim) and the row clear that closes the
breaker for a current success.
webhook_breaker_outcome_record binds the function here
and calls it at the exact original position, so every
existing caller is unchanged.

The body reads no module-level collaborator: it works
only on the connection, the fetched row, and the values
the caller passes in, so this leaf imports nothing and
there is no patch surface to preserve inside it. Patch
asymmetry: rebinding _record_webhook_success on this
module does not rebind the name
webhook_breaker_outcome_record imported at load time
(zero existing patch sites on the new name,
grep-verified); patch
webhook_breaker_outcome_record._record_webhook_success
to intercept the outcome body. The function returns
handled: True means the caller returns at once (this
body already committed); False means the caller commits
and runs the mirror sync with opened False and failures
None, exactly as the inline original fell through.
"""


def _record_webhook_success(conn, dataset_id, now, row,
                            claim_matches, bypass):
    stale = bool(
        row and not bypass
        and not claim_matches
        and (row[2] > now
             or (row[2] > 0 and row[3] > now)))
    if not stale:
        conn.execute(
            "DELETE FROM webhook_circuit "
            "WHERE dataset_id = ?", (dataset_id,))
        return False
    conn.commit()
    return True
