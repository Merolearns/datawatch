"""Pilot stage section of the weekly measurement report.

Extracted from events_report.py (track QK). This module is the
patch target for stage_lines: patch
events_report_stages.stage_lines, not events_report.stage_lines,
for leaf-internal resolution; report in events_report calls it
through its own re-export binding. The row loader lives in
events_report_load (track VB) and is passed in, so event
decoding stays single-sourced there. Stage counts come from pilot stage-change
history through the week boundaries; the recorded-stage, MRR, and
paid-amount lines read the current pilot records. Recruited and
churned pilots never count as active.
"""

import json
from collections import Counter

from events_schema import STAGES


def stage_lines(conn, pilots, start, end, load):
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

    lines = []
    metrics = {}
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
    return lines, metrics
