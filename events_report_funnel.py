"""Funnel, template leaderboard, and checker failure pass of
the weekly measurement report.

Extracted from events_report.py (track VD). This module is the
patch target for funnel_lines: patch
events_report_funnel.funnel_lines, not
events_report.funnel_lines, for leaf-internal resolution;
report in events_report calls it through its own re-export
binding. The actor stitching and eligibility predicates are
passed in from report, so identity and eligibility rules stay
single-sourced there. One pass over the current week feeds
the funnel, the template leaderboard, and checker failures.
The pass writes its funnel, template, and failure totals into
the caller's metrics dict in the same order the inline block
did, and returns the section lines plus the failure counts;
report prints the failure counts after the pilot section,
exactly as before. The block was previously inline in report
and not picklable by path; this function pickles under the
events_report_funnel path, and no application module uses
pickle at runtime.
"""

from collections import Counter, defaultdict

from events_report_window import FUNNEL
from events_schema import SOURCES


def funnel_lines(current, actor, eligible, metrics):
    lines = []
    # One pass over the current week feeds the funnel, the template
    # leaderboard, and checker failures.
    funnel_types = dict(FUNNEL)
    labels_by_type = defaultdict(list)
    for label, types in FUNNEL:
        for typ in types:
            labels_by_type[typ].append(label)
    funnel_actors = defaultdict(set)
    leaderboard = defaultdict(Counter)
    leaderboard_kinds = [
        "checker_page_view",
        "checker_run_completed",
        "checker_download",
        "signup_completed",
    ]
    failures = Counter()
    failures_by_source = Counter()
    for e in current:
        for label in labels_by_type.get(e["event_type"], ()):
            if eligible(e, funnel_types[label]):
                funnel_actors[e["source"], label].add(actor(e))
        if e["event_type"] in leaderboard_kinds:
            leaderboard[e["source"], e["props"].get("template_slug") or "unknown"][
                e["event_type"]
            ] += 1
        if e["event_type"] == "checker_run_failed":
            failure = e["props"].get("failure_class", "other")
            failures[failure] += 1
            failures_by_source[e["source"], failure] += 1
    prior_counts = {}
    for label, _types in FUNNEL:
        cells = []
        for source in SOURCES:
            n = len(funnel_actors[source, label] - {None})
            denom = prior_counts.get(source)
            conversion = f"{n / denom:.1%}" if denom else "n/a"
            cells.append(f"{n} ({conversion})")
            metrics[source, "funnel:" + label] = n
            prior_counts[source] = n
        lines.append(label + " | " + " | ".join(cells))
    lines.append(
        "Template leaderboard: source | slug | page views | runs | download beacons | signups"
    )
    for (source, template), counts in sorted(leaderboard.items()):
        lines.append(
            f"{source} | {template} | "
            + " | ".join(str(counts[k]) for k in leaderboard_kinds)
        )
        for k in leaderboard_kinds:
            metrics[source, f"template:{template}:{k}"] = counts[k]
    for failure in failures:
        for source in SOURCES:
            metrics[source, "failure:" + failure] = failures_by_source[
                source, failure
            ]
    return lines, failures
