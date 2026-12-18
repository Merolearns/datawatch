"""Acknowledgement cadence windows (track JA).

Extracted verbatim from ack_core.py; ack_core re-exports every
name here so existing callers are unchanged. Leaf module:
imports dbconn, timeutil, and the standard library only; never
imports ack_core, acks, or store. Patch constants and helpers
here, not on ack_core, when a test needs to change behavior.
"""

import json
import math
import statistics
from datetime import datetime

import dbconn
import timeutil


_connect = dbconn.connect


# Provisional backfill: guards recorded from a delivery stay
# provisional for this many days. The owner can confirm them,
# adjust them to explicit values, or roll back to unlimited;
# silence auto-confirms with an alert, so a limit learned from
# one anomalous file is never the final word without a chance
# to object.
ACK_BACKFILL_PROVISIONAL_DAYS = 14
# Forced review: a legacy acknowledgement on a scheduled-only
# dataset (enabled schedule, no source URL, so only scheduled
# re-checks of the stored file run) never meets a real
# delivery to backfill from. It gets a review deadline this
# many days out, a warning this many days before, and pauses
# at the deadline until the owner sets explicit limits or a
# real delivery backfills it.
ACK_REVIEW_DEADLINE_DAYS = 30
ACK_REVIEW_WARNING_DAYS = 7
# Cadence scaling: a monthly or quarterly dataset must not
# auto-confirm provisional limits, or pause a legacy
# acknowledgement, before a second delivery can prove them.
# Both windows scale to twice the median delivery interval
# plus three days, floored at the fixed windows above and
# capped so silence still resolves in bounded time.
ACK_PROVISIONAL_MAX_DAYS = 120
ACK_REVIEW_MAX_DAYS = 180
ACK_CADENCE_HEADROOM_DAYS = 3
MAX_EXPECTED_INTERVAL_DAYS = 365


def ack_window_days(interval_days, floor_days, cap_days):
    """Review window for a delivery interval in days (float or
    None): max(floor, ceil(2 * interval + 3)), capped."""
    if interval_days is None:
        return floor_days
    scaled = math.ceil(
        2 * interval_days + ACK_CADENCE_HEADROOM_DAYS
    )
    return min(cap_days, max(floor_days, scaled))


def dataset_delivery_interval_days(db_path, dataset_id):
    """Median gap in days between real deliveries, or the
    owner-stated expected interval when history is too thin
    (fewer than two deliveries). Returns (days_or_None,
    basis) where basis is "history", "setting", or None.
    Scheduled re-checks never count as deliveries."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT created_at FROM runs"
            " WHERE dataset_id = ?"
            " AND source IN ('manual', 'api', 'url')"
            " AND total_rows > 0"
            " ORDER BY created_at DESC, id DESC LIMIT 60",
            (dataset_id,),
        ).fetchall()
        setting = conn.execute(
            "SELECT expected_interval_days FROM dataset_settings"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
    stamps = []
    for row in rows:
        try:
            stamps.append(datetime.fromisoformat(row[0]))
        except (TypeError, ValueError):
            continue
    # One delivery day counts once: a correction burst on one
    # day, or several uploads in a day, must not collapse the
    # measured interval toward zero.
    days = sorted({stamp.date() for stamp in stamps})[-30:]
    gaps = [
        (later - earlier).days
        for earlier, later in zip(days, days[1:])
        if later > earlier
    ]
    if gaps:
        return statistics.median(gaps), "history"
    if setting is not None and setting[0]:
        return float(setting[0]), "setting"
    return None, None


def ack_cadence_windows(db_path, dataset_id):
    """Provisional and forced-review window lengths in days
    for a dataset, with the interval they came from, for
    disclosure on the dataset page."""
    interval, basis = dataset_delivery_interval_days(
        db_path, dataset_id
    )
    provisional = ack_window_days(
        interval,
        ACK_BACKFILL_PROVISIONAL_DAYS,
        ACK_PROVISIONAL_MAX_DAYS,
    )
    review = ack_window_days(
        interval,
        ACK_REVIEW_DEADLINE_DAYS,
        ACK_REVIEW_MAX_DAYS,
    )
    return {
        "interval_days": interval,
        "basis": basis,
        "provisional_days": provisional,
        "review_days": review,
        "provisional_capped": (
            provisional >= ACK_PROVISIONAL_MAX_DAYS
        ),
        "review_capped": review >= ACK_REVIEW_MAX_DAYS,
        "floored": (
            provisional <= ACK_BACKFILL_PROVISIONAL_DAYS
            and review <= ACK_REVIEW_DEADLINE_DAYS
        ),
    }


def cadence_basis_snapshot(windows, kind, now=None):
    """JSON-able snapshot of the cadence basis behind one
    operative date. kind is "provisional" or "review".
    basis is "history" (median delivery interval), "setting"
    (owner-stated expected interval), or "thin" (history too
    thin, floor window). capped/floored say whether the cap
    or floor, rather than cadence, set the window."""
    window = windows[f"{kind}_days"]
    floor = (
        ACK_BACKFILL_PROVISIONAL_DAYS
        if kind == "provisional"
        else ACK_REVIEW_DEADLINE_DAYS
    )
    cap = (
        ACK_PROVISIONAL_MAX_DAYS
        if kind == "provisional"
        else ACK_REVIEW_MAX_DAYS
    )
    interval = windows.get("interval_days")
    return {
        "basis": windows.get("basis") or "thin",
        "interval_days": interval,
        "window_days": window,
        "capped": bool(interval is not None and window >= cap),
        "floored": bool(window <= floor),
        "set_at": (now or timeutil.utc_now()).isoformat(),
    }


def _parse_cadence_basis(raw):
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None
