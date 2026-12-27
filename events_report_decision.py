"""Decision read for the weekly measurement report.

Extracted from events_report.py (track VF). This module is the
patch target for decision_line: patch
events_report_decision.decision_line, not
events_report.decision_line, for leaf-internal resolution;
report in events_report calls it through its own re-export
binding, so patching events_report.decision_line intercepts
report while patching this module's attribute does not rebind
events_report. The read is a single bounded lookup of the
recorded decision for the report's week, returning the full
rendered line: the stored decision text, or the plain
no-decision wording when no row exists. The archived-week
rendering in events_report_archive keeps its own inline copy
of the same read; this extraction does not change it. The
block was previously inline in report and not picklable by
path; this function pickles under the events_report_decision
path, and no application module uses pickle at runtime.
"""


def decision_line(conn, start):
    decision = conn.execute(
        "SELECT decision FROM measurement_weekly_decisions WHERE week_start=?",
        (str(start),),
    ).fetchone()
    return "Decision: " + (decision[0] if decision else "No decision recorded.")
