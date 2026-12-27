"""Window loading for the weekly measurement report.

Extracted from events_report.py (track VB). This module is the
patch target for load_event and load_window: patch
events_report_load.load_event for leaf-internal resolution
(the window decode inside load_window reads this module's own
binding); report in events_report calls load_window through
its own re-export binding and passes its own load_event
binding to the stage and pilot sections, so a patch on
events_report.load_window or events_report.load_event
intercepts report, while a patch on the leaf attributes does
not rebind events_report. load_event decodes one stored row:
the row as a dict, its properties parsed, and its UTC day.
load_window reads the bounded two-week window and splits it
into the current and prior weeks by UTC day. The loader was
previously a nested function inside report and not picklable
by path; load_event and load_window pickle under the
events_report_load path, and no application module uses
pickle at runtime.
"""

import json
from datetime import datetime, timedelta, timezone


def load_event(row):
    e = dict(row)
    e["props"] = json.loads(e["properties_json"])
    e["day"] = (
        datetime.fromisoformat(e["occurred_at"]).astimezone(timezone.utc).date()
    )
    return e


def load_window(conn, previous, start, end):
    window = [
        load_event(row)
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
    return current, prior
