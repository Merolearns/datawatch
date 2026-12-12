"""Seed a synthetic measurement history and time the weekly report.

Usage: python scripts/measure_report.py [event_count] [pilot_count]

Builds a scratch database (never touches production data): most events
sit in the retained history before the report week, a smaller slice in
the report week and the week before, spread across pilots and organic
actors. Prints seed size and report wall time so report performance can
be compared before and after changes.
"""

import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import events  # noqa: E402
import store  # noqa: E402

TYPES = [
    "checker_page_view",
    "checker_run_completed",
    "checker_download",
    "signup_completed",
    "contract_saved",
    "contract_run",
    "contract_repeat_3",
    "share_link_opened",
    "second_contract_created",
    "checker_run_failed",
]


def props_for(event_type):
    if event_type == "contract_saved":
        return {"is_first_contract": True}
    if event_type == "contract_run":
        return {"run_source": "manual"}
    if event_type == "share_link_opened":
        return {"viewer_kind": "non_owner"}
    if event_type == "checker_run_failed":
        return {"failure_class": "parse"}
    if event_type.startswith("checker"):
        return {"template_slug": "shopify-products"}
    return {}


def main():
    total = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
    pilots = int(sys.argv[2]) if len(sys.argv) > 2 else 50
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        store.init_db(path)
        start = events.week_start()
        rows = []
        for i in range(total):
            # 90% retained history, 5% previous week, 5% report week.
            bucket = i % 20
            if bucket < 18:
                day = start - timedelta(days=14 + (i % 300))
            elif bucket == 18:
                day = start - timedelta(days=1 + (i % 6))
            else:
                day = start + timedelta(days=i % 6)
            when = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            when += timedelta(seconds=i % 86_000)
            event_type = TYPES[(i // 7) % len(TYPES)]
            pilot_id = (i % pilots) + 1 if i % 3 == 0 else None
            user_id = (i % 500) + 1
            rows.append(
                (
                    event_type,
                    when.isoformat(),
                    "pilot" if pilot_id else "organic",
                    user_id,
                    f"anon{i % 5000}",
                    (i % 200) + 1,
                    pilot_id,
                    json.dumps(props_for(event_type)),
                )
            )
        conn = events.connect(path)
        try:
            with conn:
                conn.executemany(
                    "INSERT INTO pilot_records (id, user_id, label, stage,"
                    " created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
                    [
                        (p, p, f"Pilot {p}", events.now(), events.now())
                        for p in range(1, pilots + 1)
                    ],
                )
                conn.executemany(
                    "INSERT INTO measurement_events (event_type, occurred_at,"
                    " source, user_id, anon_id_hash, dataset_id, pilot_id,"
                    " properties_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            began = time.perf_counter()
            text = events.report(conn, week=str(start))
            elapsed = time.perf_counter() - began
        finally:
            conn.close()
        print(f"events={total} pilots={pilots} report_seconds={elapsed:.3f}")
        print(text.splitlines()[4])
    finally:
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.unlink(path + suffix)


if __name__ == "__main__":
    main()
