"""Schedule and alert-threshold fields of the recurring settings form (track RZ).

Extracted from recurring_settings: the freshness deadline, the UTC
offset, the expected interval, and the row-count change fields of
the per-dataset recurring settings form, parsed and validated into
the settings dict in place. apply_schedule_fields returns the
error message for the first invalid field, or None when every
field parsed; the caller renders the message through its own
error page helper, so the response behavior is unchanged.

_TIME_RE lives here now; recurring_settings re-exports it by
identity and recurring re-exports it onward. Patch this module
for the field parsing itself; patch recurring_settings for the
view and the limiter seam.
"""

import math
import re

import store

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def apply_schedule_fields(form, settings):
    freshness_time = (form.get("freshness_time") or "").strip()
    if freshness_time and not _TIME_RE.match(freshness_time):
        return "Delivery deadline must be HH:MM (24-hour)."
    settings["freshness_time"] = freshness_time or None

    offset_raw = (form.get("freshness_utc_offset_minutes") or "").strip()
    settings["freshness_utc_offset_minutes"] = None
    if offset_raw:
        try:
            offset = int(offset_raw)
        except ValueError:
            offset = None
        if offset is None or not -720 <= offset <= 840:
            return "UTC offset must be whole minutes from -720 to 840."
        settings["freshness_utc_offset_minutes"] = offset

    interval_raw = (
        form.get("expected_interval_days") or ""
    ).strip()
    settings["expected_interval_days"] = None
    if interval_raw:
        try:
            interval_days = int(interval_raw)
        except ValueError:
            interval_days = 0
        if not 1 <= interval_days <= store.MAX_EXPECTED_INTERVAL_DAYS:
            return (
                "Expected interval must be whole days from 1 "
                f"to {store.MAX_EXPECTED_INTERVAL_DAYS}, or "
                "blank."
            )
        settings["expected_interval_days"] = interval_days

    pct_raw = (form.get("row_count_change_pct") or "").strip()
    settings["row_count_change_pct"] = None
    if pct_raw:
        try:
            pct = float(pct_raw)
        except ValueError:
            pct = math.nan
        if not 0 <= pct <= 1000:
            return "Row count change must be a number from 0 to 1000."
        settings["row_count_change_pct"] = pct

    return None
