"""Archived-week rendering for the weekly measurement report.

Extracted from events_report.py (track OL). This module is the
patch target for archived_week_report: patch
events_report_archive.archived_week_report, not
events_report.archived_week_report, for leaf-internal resolution;
report in events_report calls it through its own re-export
binding. The retention check itself stays in events_report,
which resolves retention_cutoff through events_report_window.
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
