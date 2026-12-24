"""Weekly measurement report for DataWatch.

Extracted from events.py (track GR). This module is the patch
target for report: patch events_report.report, not
events.report. The window helpers and FUNNEL live in
events_report_window (track KW) and are re-exported here;
report resolves them through these bindings. The archived-week
rendering lives in events_report_archive (track OL) and is
re-exported here; report calls it through that binding. The
pilot section lives in events_report_pilots (track QG) and is
re-exported here; report calls it through that binding.
"""

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from events_report_archive import archived_week_report  # noqa: F401  (re-exported)
from events_report_pilots import pilot_lines  # noqa: F401  (re-exported)
from events_report_window import (  # noqa: F401  (re-exported)
    FUNNEL,
    now,
    retention_cutoff,
    week_start,
)
from events_schema import SOURCES, STAGES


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
    def load(row):
        e = dict(row)
        e["props"] = json.loads(e["properties_json"])
        e["day"] = (
            datetime.fromisoformat(e["occurred_at"]).astimezone(timezone.utc).date()
        )
        return e

    window = [
        load(row)
        for row in conn.execute(
            "SELECT * FROM measurement_events"
            " WHERE occurred_at >= ? AND occurred_at < ?"
            " ORDER BY occurred_at,id",
            # Two days of slack: day membership is decided in UTC below,
            # and a stored offset can shift the string date by a day.
            ((previous - timedelta(days=2)).isoformat(), end.isoformat()),
        )
    ]
    current = [e for e in window if start <= e["day"] < end]
    prior = [e for e in window if previous <= e["day"] < start]
    # Stitch anonymous history to signup across weeks, using stored
    # account linkage. The first link in time order wins.
    links = {}
    for anon_id_hash, user_id in conn.execute(
        "SELECT anon_id_hash, user_id FROM ("
        " SELECT anon_id_hash, user_id,"
        " ROW_NUMBER() OVER (PARTITION BY anon_id_hash"
        " ORDER BY occurred_at,id) AS rn"
        " FROM measurement_events"
        " WHERE anon_id_hash IS NOT NULL AND user_id IS NOT NULL"
        " AND occurred_at < ?"
        ") WHERE rn = 1",
        (end.isoformat(),),
    ):
        links[anon_id_hash] = user_id

    def actor(e):
        uid = e["user_id"] or links.get(e["anon_id_hash"])
        return (
            ("user", uid)
            if uid
            else (
                ("anon", e["anon_id_hash"])
                if e["anon_id_hash"]
                else (("pilot", e["pilot_id"]) if e["pilot_id"] else None)
            )
        )

    def eligible(e, types):
        return (
            e["event_type"] in types
            and (
                e["event_type"] != "contract_saved"
                or e["props"].get("is_first_contract")
            )
            and (
                e["event_type"] != "price_stated"
                or e["props"].get("response") == "stated"
            )
        )

    lines = [
        f"DataWatch weekly measurement: {start} to {end} (UTC, end exclusive)",
        "Weekly steps are not a strict cohort; later steps can exceed earlier ones.",
        "Repeat deliveries and stated prices are the pilot signals.",
        "Headline (events this week, previous week, change):",
    ]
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
    pilots = [dict(r) for r in conn.execute("SELECT * FROM pilot_records ORDER BY id")]

    stage_rows = [
        load(row)
        for row in conn.execute(
            "SELECT * FROM measurement_events"
            " WHERE event_type = 'pilot_stage_changed'"
            " AND pilot_id IS NOT NULL AND occurred_at < ?"
            " ORDER BY occurred_at,id",
            (end.isoformat(),),
        )
    ]

    def stages_at(boundary):
        state = {}
        for e in stage_rows:
            if e["day"] < boundary:
                state[e["pilot_id"]] = e["props"].get("stage")
        return Counter(
            stage for stage in state.values() if stage not in ("recruited", "churned")
        )

    active_now, active_before = stages_at(end), stages_at(start)
    for stage in STAGES:
        if stage in ("recruited", "churned"):
            continue
        a, b = active_now[stage], active_before[stage]
        lines.append(f"active pilots {stage}: {a} | {b} | {a - b:+d}")
        metrics["pilot", "active pilots " + stage] = a
    stages = Counter(
        p["stage"] for p in pilots if p["stage"] not in ("recruited", "churned")
    )
    lines += [
        "Active pilots by recorded stage (current state): "
        + json.dumps(stages, sort_keys=True),
        "MRR: not available until billing exists.",
        "Recorded paid pilot amounts (current records, cents): "
        + str(sum(p["paid_amount_cents"] or 0 for p in pilots)),
        "Funnel: step | organic actors (conversion) | pilot actors (conversion)",
    ]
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
    lines.extend(pilot_lines(conn, pilots, end, load))
    for failure in failures:
        for source in SOURCES:
            metrics[source, "failure:" + failure] = failures_by_source[
                source, failure
            ]
    lines += [
        "Checker failures: " + json.dumps(failures, sort_keys=True),
        "Support questions: not tracked; no source exists.",
        "Forwarded means a non-owner session. A logged-out owner counts as non-owner.",
        "Pilot state, hand-fixes, and price answers are current records; delivery history is limited by raw retention.",
    ]
    decision = conn.execute(
        "SELECT decision FROM measurement_weekly_decisions WHERE week_start=?",
        (str(start),),
    ).fetchone()
    lines.append("Decision: " + (decision[0] if decision else "No decision recorded."))
    if save_snapshot:
        conn.execute(
            "DELETE FROM measurement_weekly_aggregates WHERE week_start=?",
            (str(start),),
        )
        for (source, metric), value in metrics.items():
            conn.execute(
                "INSERT OR REPLACE INTO measurement_weekly_aggregates VALUES (?,?,?,?,?)",
                (str(start), source, metric, value, now()),
            )
    return "\n".join(lines)
