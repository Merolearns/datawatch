"""Admin ops note backfill section (track MS).

Extracted from admin_ops_note_sections: _backfill_lines builds the
webhook hourly-cap backfill lines for the operator note (the latest
fallback admissions written back after a database outage, earlier
events from the backfill history, and the lifetime total). Counts
and times only, never payloads. admin_ops_note_sections re-exports
it, so the rendered note is unchanged. admin_ops_note_backfill is
canonical: patch _backfill_lines here, not through
admin_ops_note_sections.
"""

import monitor


def _backfill_lines(db_path):
    lines = []
    # Hourly-cap backfill note (track CP): fallback
    # admissions written back after a database outage,
    # count and time only, persisted with the backfill
    # so this survives a restart.
    backfill = monitor.last_webhook_backfill(
        db_path)
    lines.append(
        "Webhook hourly-cap backfill: "
        + (str(backfill[0])
           + " fallback admission"
           + ("" if backfill[0] == 1 else "s")
           + " written back at "
           + backfill[1][:16].replace("T", " ")
           + " UTC; the persisted hourly caps "
           "include them, so a dataset already at "
           "its cap stays stopped until its hour "
           "passes. No action needed."
           + (f" {backfill[2]} older fallback "
              "admission"
              + ("" if backfill[2] == 1 else "s")
              + " had already aged out of the "
              "hour and were not written back."
              if len(backfill) > 2 and backfill[2]
              else "")
           if backfill else
           "none recorded. Admissions granted "
           "while the database is unreachable are "
           "written back into the persisted hourly "
           "caps on recovery and noted here."))
    # Backfill history (track CR): the last ten
    # recovery events, newest first, count and time
    # only.
    for event in monitor.webhook_backfill_history(
            db_path)[1:]:
        lines.append(
            "Earlier backfill: "
            + str(event[0]) + " fallback admission"
            + ("" if event[0] == 1 else "s")
            + " written back at "
            + event[1][:16].replace("T", " ")
            + " UTC"
            + (f"; {event[2]} older admission"
               + ("" if event[2] == 1 else "s")
               + " aged out and were not written "
               "back."
               if len(event) > 2 and event[2]
               else "."))
    # Lifetime total (track CY): pruning the
    # history to ten events never loses the count.
    if backfill and len(backfill) > 4:
        lines.append(
            "Backfill recorded total: "
            + str(backfill[3]) + " backfill event"
            + ("" if backfill[3] == 1 else "s")
            + ", " + str(backfill[4])
            + " fallback admission"
            + ("" if backfill[4] == 1 else "s")
            + " written back in total since "
            "tracking began; events pruned before "
            "then are not counted. The list above "
            "shows the last ten events.")
    return lines
