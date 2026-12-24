"""Admin ops note mail section (track NX).

Extracted from admin_ops_note_sections: _mail_lines builds the
mail lines for the operator note (this process's sent, failed,
cap-stopped, and circuit-stopped counts, the daily cap, the
cap usage by pool, and the circuit breaker state). Counts
only, never message contents, addresses, or secrets.
admin_ops_note_sections re-exports it, so the rendered note
is unchanged. admin_ops_note_mail is canonical: patch
_mail_lines here, not through admin_ops_note_sections.
"""

import mailer


def _mail_lines():
    lines = []
    mail_counts = mailer.counters()
    lines.append(
        "Mail this process: sent "
        + str(mail_counts["sent"])
        + ", failed " + str(mail_counts["failed"])
        + ", stopped by daily cap "
        + str(mail_counts["capped"])
        + ", stopped by circuit breaker "
        + str(mail_counts["circuit_open"])
        + " (daily cap "
        + str(mailer.daily_cap()) + ")")
    pools = mailer.pool_usage()
    lines.append(
        "Mail cap usage today by pool: alert "
        + str(pools["alert"][0]) + " of "
        + str(pools["alert"][1])
        + ", other (verification and reset) "
        + str(pools["other"][0]) + " of "
        + str(pools["other"][1])
        + " daily cap")
    mail_circuit = mailer.circuit_state()
    lines.append(
        "Mail sending: "
        + ("recovery test send running after a "
           "pause; other mail is dropped, not "
           "queued, until it resolves by "
           + (mail_circuit["probe_resume"] or "")[:16]
           .replace("T", " ")
           + " UTC. If it succeeds, sending "
           "resumes; if the provider fails again, "
           "mail pauses for another 15 minutes."
           if mail_circuit.get("probe")
           else "paused until " + mail_circuit["resume"]
           + " UTC after repeated provider "
           "failures; mail blocked while paused is "
           "dropped, not queued. Reset it below "
           "once the provider problem is fixed; "
           "resetting resumes future mail and "
           "clears the failure count, but does not "
           "resend dropped mail."
           if mail_circuit["open"]
           else "sending normally"
           + (f" ({mail_circuit['failures']} of "
              f"{mailer.CIRCUIT_FAILURES} provider "
              "failures in the last hour; sending "
              "pauses at "
              f"{mailer.CIRCUIT_FAILURES})"
              if mail_circuit["failures"] else "")))
    return lines
