"""Weekly measurement report for DataWatch.

Extracted from events.py (track GR). This module is the patch
target for report: patch events_report.report, not
events.report. The window helpers and FUNNEL live in
events_report_window (track KW) and are re-exported here;
report resolves them through these bindings. The archived-week
rendering lives in events_report_archive (track OL) and is
re-exported here; report calls it through that binding. The
pilot section lives in events_report_pilots (track QG) and is
re-exported here; report calls it through that binding. The
pilot stage section lives in events_report_stages (track QK)
and is re-exported here; report calls it through that binding.
The headline section lives in events_report_headlines (track
RV) and is re-exported here; report calls it through that
binding. The snapshot save lives in events_report_snapshot
(track US) and is re-exported here; report calls it through
that binding and passes its own now binding in. The
eligibility predicate lives in events_report_eligible (track
UU) and is re-exported here; report passes it to the headline
section and calls it in the funnel pass through that binding.
The actor stitching lives in events_report_actors (track UW)
and is re-exported here; report builds its actor through those
bindings. The window loading lives in events_report_load
(track VB) and is re-exported here; report calls it through
that binding and passes its load_event binding to the stage
and pilot sections. The funnel, template leaderboard, and
checker failure pass lives in events_report_funnel (track
VD) and is re-exported here; report calls it through that
binding and prints the failure counts it returns after the
pilot section. The decision read lives in
events_report_decision (track VF) and is re-exported here;
report calls it through that binding.
"""

import json
from datetime import timedelta

from events_report_actors import load_links, make_actor  # noqa: F401  (re-exported)
from events_report_archive import archived_week_report  # noqa: F401  (re-exported)
from events_report_decision import decision_line  # noqa: F401  (re-exported)
from events_report_eligible import eligible  # noqa: F401  (re-exported)
from events_report_funnel import funnel_lines  # noqa: F401  (re-exported)
from events_report_headlines import headline_lines  # noqa: F401  (re-exported)
from events_report_load import load_event, load_window  # noqa: F401  (re-exported)
from events_report_pilots import pilot_lines  # noqa: F401  (re-exported)
from events_report_snapshot import save_weekly_snapshot  # noqa: F401  (re-exported)
from events_report_stages import stage_lines  # noqa: F401  (re-exported)
from events_report_window import (  # noqa: F401  (re-exported)
    FUNNEL,
    now,
    retention_cutoff,
    week_start,
)
from events_schema import SOURCES  # noqa: F401  (re-exported)
from events_schema import STAGES  # noqa: F401  (re-exported)


def report(conn, week=None, save_snapshot=False):
    start = week_start(week)
    try:
        end = start + timedelta(days=7)
        previous = start - timedelta(days=7)
    except OverflowError:
        raise ValueError("Week date out of supported range") from None
    if start < retention_cutoff().date():
        return archived_week_report(conn, start, end)
    # Bounded reads only: the two-week window, anonymous-to-account
    # links, pilot stage history, and pilot delivery history. The report
    # never loads the whole retained history, so its cost stays linear
    # in the window plus pilot activity instead of growing with every
    # event ever recorded (the old version scanned all retained events
    # once per pilot, per headline, and per funnel step).
    current, prior = load_window(conn, previous, start, end)
    actor = make_actor(load_links(conn, end))

    lines = [
        f"DataWatch weekly measurement: {start} to {end} (UTC, end exclusive)",
        "Weekly steps are not a strict cohort; later steps can exceed earlier ones.",
        "Repeat deliveries and stated prices are the pilot signals.",
        "Headline (events this week, previous week, change):",
    ]
    headline_section, metrics = headline_lines(current, prior, actor, eligible)
    lines.extend(headline_section)
    pilots = [dict(r) for r in conn.execute("SELECT * FROM pilot_records ORDER BY id")]

    stage_section, stage_metrics = stage_lines(conn, pilots, start, end, load_event)
    lines.extend(stage_section)
    metrics.update(stage_metrics)
    funnel_section, failures = funnel_lines(current, actor, eligible, metrics)
    lines.extend(funnel_section)
    lines.extend(pilot_lines(conn, pilots, end, load_event))
    lines += [
        "Checker failures: " + json.dumps(failures, sort_keys=True),
        "Support questions: not tracked; no source exists.",
        "Forwarded means a non-owner session. A logged-out owner counts as non-owner.",
        "Pilot state, hand-fixes, and price answers are current records; delivery history is limited by raw retention.",
    ]
    lines.append(decision_line(conn, start))
    if save_snapshot:
        save_weekly_snapshot(conn, start, metrics, now)
    return "\n".join(lines)
