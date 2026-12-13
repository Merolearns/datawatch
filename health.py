"""Dashboard health status: one plain word per dataset.

Status rules, in precedence order (first match wins):

1. "Late": a freshness deadline is set, today's local deadline has
   passed, the dataset existed before that deadline, and no delivery
   (manual, API, or URL-fetch run with rows) arrived in the window
   since the previous deadline. This mirrors the freshness alert rule
   in monitor.evaluate_freshness, so the dashboard and the alert agree.
2. "Failing": the latest run has errors. Warnings alone do not fail.
3. "No data yet": the dataset has never had a run.
4. "Healthy": everything else.
5. "Archived": the owner archived the dataset; scheduling,
   alerts, and deadlines are stopped, so it never counts as a
   problem and sorts after Healthy.

Freshness state is reported separately from the status word:
"not set", "late", "due soon" (next deadline within two hours and no
delivery yet in the current window), or "ok".

Sorting puts problems first: Late, Failing, No data yet, Healthy.
The sample dataset always sorts last and never counts as a problem.
"""

import datetime

DUE_SOON = datetime.timedelta(hours=2)
STATUS_ORDER = {
    "Late": 0, "Failing": 1, "No data yet": 2, "Healthy": 3,
    "Archived": 4,
}
# Dashboard filter slugs mapped to status words. "all" is the default
# and matches every status; unknown slugs fall back to "all".
STATUS_FILTERS = {
    "all": None,
    "late": "Late",
    "failing": "Failing",
    "no-data": "No data yet",
    "healthy": "Healthy",
    "archived": "Archived",
}


def _parse_iso(value):
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def freshness_state(row, now):
    """One of: not set, late, due soon, ok."""
    freshness_time = row.get("freshness_time")
    if not freshness_time:
        return "not set"
    try:
        hour, minute = (int(part) for part in freshness_time.split(":"))
    except (TypeError, ValueError):
        return "not set"
    offset = datetime.timedelta(
        minutes=row.get("freshness_utc_offset_minutes") or 0
    )
    local_now = now + offset
    deadline_local = local_now.replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    last_delivery = _parse_iso(row.get("last_delivery_at"))
    if local_now >= deadline_local:
        deadline_utc = deadline_local - offset
        previous_deadline = deadline_utc - datetime.timedelta(days=1)
        created = _parse_iso(row.get("created_at"))
        delivered = (
            last_delivery is not None
            and previous_deadline < last_delivery <= deadline_utc
        )
        if delivered:
            return "ok"
        if created is not None and created > deadline_utc:
            # Created after today's deadline; first deadline is tomorrow.
            return "ok"
        return "late"
    # Deadline still ahead today: due soon when it is close and the
    # current window has no delivery yet.
    deadline_utc = deadline_local - offset
    previous_deadline = deadline_utc - datetime.timedelta(days=1)
    delivered = (
        last_delivery is not None and previous_deadline < last_delivery
    )
    if not delivered and deadline_utc - now <= DUE_SOON:
        return "due soon"
    return "ok"


def dataset_status(row, now=None):
    """Attach freshness_state and status to a health row; return status."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if row.get("archived_at"):
        row["freshness_state"] = "not set"
        row["status"] = "Archived"
        return "Archived"
    state = freshness_state(row, now)
    row["freshness_state"] = state
    if state == "late":
        status = "Late"
    elif row.get("last_errors"):
        status = "Failing"
    elif not row.get("run_count"):
        status = "No data yet"
    else:
        status = "Healthy"
    row["status"] = status
    return status


def sort_health(rows, now=None):
    """Annotate and sort health rows, problems first, sample last."""
    for row in rows:
        dataset_status(row, now)
    rows.sort(
        key=lambda r: (
            1 if r.get("is_sample") else 0,
            STATUS_ORDER[r["status"]],
            (r.get("name") or "").casefold(),
        )
    )
    return rows


def problem_count(rows):
    """Datasets needing attention; the sample never counts."""
    return sum(
        1
        for row in rows
        if not row.get("is_sample") and row["status"] in ("Late", "Failing")
    )


def filter_health(rows, search="", status_filter="all", tag_filter=""):
    """Filter annotated health rows by name search, status, and tag.

    Rows must already carry a status (see sort_health) and a tags list.
    Search is a case-insensitive substring match on the dataset name;
    the tag filter is an exact match against the dataset's normalized
    tags. The sample dataset filters like any other row; it stays
    labeled and last in the sorted order the caller provides.
    """
    wanted = STATUS_FILTERS.get(status_filter)
    needle = (search or "").strip().casefold()
    tag = (tag_filter or "").strip()
    return [
        row
        for row in rows
        if (wanted is None or row["status"] == wanted)
        and (not needle or needle in (row.get("name") or "").casefold())
        and (not tag or tag in (row.get("tags") or []))
    ]
