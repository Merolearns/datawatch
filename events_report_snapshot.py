"""Weekly report snapshot saving.

Extracted from events_report.py (track US). This module is the
patch target for save_weekly_snapshot: patch
events_report_snapshot.save_weekly_snapshot, not
events_report.save_weekly_snapshot, for leaf-internal
resolution; report in events_report calls it through its own
re-export binding. The clock is passed in from report's own
now binding, so a patch on events_report.now governs the
generated_at stamps exactly as it did when the block was
inline. Saving replaces the week's rows: the delete and the
inserts run on the caller's connection in the caller's
transaction scope, exactly as before. The block was previously
inline in report and not picklable by path; this function
pickles under the events_report_snapshot path, and no
application module uses pickle at runtime.
"""


def save_weekly_snapshot(conn, start, metrics, now):
    conn.execute(
        "DELETE FROM measurement_weekly_aggregates WHERE week_start=?",
        (str(start),),
    )
    for (source, metric), value in metrics.items():
        conn.execute(
            "INSERT OR REPLACE INTO measurement_weekly_aggregates VALUES (?,?,?,?,?)",
            (str(start), source, metric, value, now()),
        )
