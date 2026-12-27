"""Pilot section of the weekly measurement report.

Extracted from events_report.py (track QG). This module is the
patch target for pilot_lines: patch
events_report_pilots.pilot_lines, not events_report.pilot_lines,
for leaf-internal resolution; report in events_report calls it
through its own re-export binding. The row loader lives in
events_report_load (track VB) and is passed in, so event
decoding stays single-sourced there. A delivery is a distinct UTC day with a
client-originated run (manual, api, or fetch); scheduled
re-checks never count.
"""

from collections import defaultdict

import timeutil


def pilot_lines(conn, pilots, end, load):
    lines = [
        "Pilots (retained event history through week end): label/id | stage | deliveries on one contract | repeat contracts | forwarded opens | hand-fixes | price answer | criteria"
    ]
    # Pilot delivery and forwarding history, fetched once for all pilots
    # instead of scanning the full history per pilot.
    pilot_history = defaultdict(list)
    if pilots:
        for row in conn.execute(
            "SELECT p.id AS pilot_pk, e.* FROM pilot_records p"
            " JOIN measurement_events e"
            " ON e.pilot_id = p.id"
            " OR (p.user_id IS NOT NULL AND e.user_id = p.user_id)"
            " WHERE e.event_type IN ('contract_run', 'share_link_opened')"
            " AND e.occurred_at < ?",
            (end.isoformat(),),
        ):
            pilot_history[row["pilot_pk"]].append(load(row))
    for p in pilots:
        history = [e for e in pilot_history[p["id"]] if e["day"] < end]
        deliveries = defaultdict(set)
        for e in history:
            if (
                e["event_type"] == "contract_run"
                and e["dataset_id"] is not None
                and e["props"].get("run_source") in ("manual", "api", "fetch")
            ):
                deliveries[e["dataset_id"]].add(e["day"])
        maximum = max(map(len, deliveries.values()), default=0)
        repeats = sum(len(ds) >= 3 for ds in deliveries.values())
        if p["user_id"] is not None and end > timeutil.utc_now().date():
            counters = conn.execute(
                "SELECT measurement_delivery_count, measurement_repeat_3 FROM datasets WHERE user_id=?",
                (p["user_id"],),
            ).fetchall()
            if counters:
                maximum = max(maximum, max(r[0] for r in counters))
                repeats = max(repeats, sum(bool(r[1]) for r in counters))
        forwarded = sum(
            e["event_type"] == "share_link_opened"
            and e["props"].get("viewer_kind") == "non_owner"
            for e in history
        )
        priced = p["price_response"] == "stated" or p["paid_amount_cents"] is not None
        criteria = f"deliveries={maximum >= 3}, forwarded={forwarded > 0}, price_or_paid={priced}"
        lines.append(
            f"{p['label']}/{p['id']} | {p['stage']} | {maximum} | {repeats} | {forwarded} | {p['hand_fixes_remaining'] or 'not recorded'} | {p['price_response'] or 'not recorded'} {p['stated_price_cents'] if p['stated_price_cents'] is not None else ''} | {criteria}"
        )
        if p["note"]:
            lines.append("Pilot check-in note: " + p["note"])
    return lines
