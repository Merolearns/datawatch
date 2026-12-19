"""Saved-snapshot rendering for archived measurement weeks.

Extracted from events_report.py (track MM). This module is the
patch target for the moved name: patch
events_report_archive.archived_week_report, not
events_report.archived_week_report or
events.archived_week_report, for leaf-internal resolution;
report in events_report calls this function directly when the
requested week starts before the raw retention cutoff, so its
detail comes from the saved weekly aggregates instead of raw
events. Measurement stays first-party and bucketed only: this
renders the aggregate rows and decision already saved for the
week, never raw event detail.
"""


def archived_week_report(conn, start, end):
    snapshots = conn.execute(
        "SELECT source,metric,value FROM measurement_weekly_aggregates WHERE week_start=? ORDER BY source,metric",
        (str(start),),
    ).fetchall()
    lines = [
        f"DataWatch weekly measurement: {start} to {end} (UTC, end exclusive)",
        "Raw detail is outside the 13 calendar month retention window.",
    ]
    if snapshots:
        lines.append("Saved weekly aggregates: source | metric | value")
        lines.extend(
            f"{r['source']} | {r['metric']} | {r['value']}" for r in snapshots
        )
    else:
        lines.append("Counts unavailable: no saved aggregate snapshot.")
    decision = conn.execute(
        "SELECT decision FROM measurement_weekly_decisions WHERE week_start=?",
        (str(start),),
    ).fetchone()
    lines.extend(
        [
            "MRR: not available until billing exists.",
            "Decision: " + (decision[0] if decision else "No decision recorded."),
        ]
    )
    return "\n".join(lines)
