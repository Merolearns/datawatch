"""Headline section of the weekly measurement report.

Extracted from events_report.py (track RV). This module is the
patch target for headline_lines: patch
events_report_headlines.headline_lines, not
events_report.headline_lines, for leaf-internal resolution;
report in events_report calls it through its own re-export
binding. The actor stitching and eligibility predicates stay
in events_report.report and are passed in, so identity and
eligibility rules stay single-sourced there. Repeat
deliveries and stated prices are the headline pilot signals;
price and paid headlines count distinct pilots or actors, the
rest count events.
"""

from events_schema import SOURCES


def headline_lines(current, prior, actor, eligible):
    lines = []
    metrics = {}
    headlines = [
        ("repeat-3 contracts", "contract_repeat_3"),
        ("stated prices", "price_stated"),
        ("paid pilots", "paid_pilot_started"),
        ("checker runs", "checker_run_completed"),
        ("signups", "signup_completed"),
        ("first contracts", "contract_saved"),
        ("inferred contract drafts", "contract_draft_inferred"),
        ("template suggestions", "checker_template_suggested"),
        ("sample datasets", "sample_dataset_created"),
    ]
    headline_types = {typ for _label, typ in headlines}
    # One pass over each period. Price and paid headlines count distinct
    # pilots or actors; the rest count events. Keys carry the source, or
    # None for the all-sources headline.
    headline_counts = {}
    for period, rows in (("current", current), ("prior", prior)):
        for e in rows:
            typ = e["event_type"]
            if typ not in headline_types or not eligible(e, (typ,)):
                continue
            for source in (None, e["source"]):
                key = (period, source, typ)
                if typ in ("price_stated", "paid_pilot_started"):
                    headline_counts.setdefault(key, set()).add(
                        ("pilot", e["pilot_id"]) if e["pilot_id"] else actor(e)
                    )
                else:
                    headline_counts[key] = headline_counts.get(key, 0) + 1

    def headline_count(period, source, typ):
        value = headline_counts.get((period, source, typ), 0)
        return len(value - {None}) if isinstance(value, set) else value

    for label, typ in headlines:
        a = headline_count("current", None, typ)
        b = headline_count("prior", None, typ)
        lines.append(f"{label}: {a} | {b} | {a - b:+d}")
        for source in SOURCES:
            metrics[source, label] = headline_count("current", source, typ)
    return lines, metrics
