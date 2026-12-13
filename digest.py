"""Weekly digest: one owner-only summary of the last seven days.

This is the in-app precursor to an email digest. Nothing is emailed;
the page is computed on load from stored runs, alerts, and share
links, with bounded per-dataset queries (see store.digest_rows).

Definitions, stated on the page so the numbers are checkable:

- Window: the last 7 days up to page load (UTC).
- Delivery: a manual, API, or URL-fetch run with rows. Scheduled
  re-checks of the stored file are not deliveries.
- Score trend: last delivery score in the window minus the first,
  shown only with at least two deliveries; the average delivery
  score in the window is shown alongside.
- Alerts fired: alerts created in the window, acknowledged or not.
- Warnings: unacknowledged warning-severity violations across
  deliveries in the window. Warnings never fail a delivery; they
  are counted here so soft rules stay visible without paging
  anyone. Acknowledged warnings are excluded from that count and
  reported separately, so the exclusion is disclosed. Warnings
  that grew past an acknowledgement ceiling are back in the
  warnings count and also reported separately as excess, with
  the dataset aggregate cap and numeric deviation bound subsets
  named apart so the guard that fired is visible. The
  dataset aggregate deviation cap subset is named apart too.
  Guard totals count every guard that fired, including ones
  hidden behind another, so they do not add up to the excess
  total; they are shown beside the precedence subsets.
  Deliveries from before guard reasons were stored contribute
  a derived floor (at least the precedence guard fired),
  derived from the stored excess detail and labeled derived,
  so those guard counts are a minimum, not exact.
- Acknowledgement expiries: active warning acknowledgements
  expiring within the next seven days, per dataset.
- Near-ceiling acknowledgements: active acknowledgements whose
  latest matched volume reached at least 80 percent of their
  growth ceiling, with the matched and ceiling numbers shown.
- Active share links: distinct share links whose most recent open
  falls in the window. Open counts are cumulative per link, so this
  counts links, not individual opens.
- Late and failing are the current dashboard health statuses.
- The sample dataset is excluded from every count.
"""

import datetime

import health
import store

WINDOW_DAYS = 7


def _sum_reasons(datasets, key):
    totals = {}
    for row in datasets:
        for reason, count in (row.get(key) or {}).items():
            totals[reason] = totals.get(reason, 0) + count
    return {
        reason: totals[reason]
        for reason in (
            "ceiling", "deviation", "aggregate_cap",
            "aggregate_deviation_cap",
        )
        if reason in totals
    }


def weekly_digest(db_path, user_id, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    since = now - datetime.timedelta(days=WINDOW_DAYS)
    rows = store.digest_rows(db_path, user_id, since.isoformat())
    upcoming_expiries = store.upcoming_ack_expiries(
        db_path, user_id, now=now, days=WINDOW_DAYS
    )
    near_ceiling = store.near_ceiling_acknowledgements(
        db_path, user_id, now=now
    )
    review_queue = store.ack_review_queue(
        db_path, user_id, now=now
    )
    health_rows = {
        row["id"]: row
        for row in health.sort_health(store.dataset_health(db_path, user_id), now)
    }
    datasets = []
    for row in rows:
        if row["is_sample"]:
            continue
        health_row = health_rows.get(row["id"], {})
        trend = None
        if row["deliveries"] >= 2 and row["first_score"] is not None:
            trend = round(row["last_score"] - row["first_score"], 1)
        datasets.append(
            {
                **row,
                "upcoming_ack_expiries": upcoming_expiries.get(
                    row["id"], 0
                ),
                "near_ceiling_acknowledgements": near_ceiling.get(
                    row["id"], []
                ),
                "ack_review_queue": review_queue.get(
                    row["id"]
                ),
                "status": health_row.get("status", "No data yet"),
                "trend": trend,
                "avg_score": (
                    round(row["avg_score"], 1)
                    if row["avg_score"] is not None
                    else None
                ),
            }
        )
    # Problems first, then most deliveries, then name: the digest is
    # read top-down for what needs attention.
    datasets.sort(
        key=lambda r: (
            health.STATUS_ORDER[r["status"]],
            -r["deliveries"],
            (r["name"] or "").casefold(),
        )
    )
    totals = {
        "datasets": len(datasets),
        "deliveries": sum(r["deliveries"] for r in datasets),
        "alerts_fired": sum(r["alerts_fired"] for r in datasets),
        "warnings": sum(r.get("warnings_total") or 0 for r in datasets),
        "acknowledged_warnings": sum(
            r.get("acknowledged_warnings_total") or 0 for r in datasets
        ),
        "acknowledgement_excess_warnings": sum(
            r.get("acknowledgement_excess_total") or 0 for r in datasets
        ),
        "acknowledgement_aggregate_excess_warnings": sum(
            r.get("acknowledgement_aggregate_excess_total") or 0
            for r in datasets
        ),
        "acknowledgement_deviation_excess_warnings": sum(
            r.get("acknowledgement_deviation_excess_total") or 0
            for r in datasets
        ),
        "acknowledgement_aggregate_deviation_excess_warnings": sum(
            r.get(
                "acknowledgement_aggregate_deviation_excess_total"
            ) or 0
            for r in datasets
        ),
        # Guard totals across deliveries: precedence counts
        # each excess warning once, guard counts every guard
        # that fired and does not add up.
        "acknowledgement_excess_reasons": _sum_reasons(
            datasets, "acknowledgement_excess_reasons"
        ),
        "acknowledgement_guard_reasons": _sum_reasons(
            datasets, "acknowledgement_guard_reasons"
        ),
        # Deliveries whose guard counts include a derived
        # floor from stored detail that predates guard
        # reasons; labeled on the page as a minimum.
        "acknowledgement_guard_derived_runs": sum(
            r.get("acknowledgement_guard_derived_runs") or 0
            for r in datasets
        ),
        "upcoming_ack_expiries": sum(
            r["upcoming_ack_expiries"] for r in datasets
        ),
        "near_ceiling_acknowledgements": sum(
            len(r["near_ceiling_acknowledgements"]) for r in datasets
        ),
        "ack_review_queue": sum(
            (
                r["ack_review_queue"]["provisional"]
                + r["ack_review_queue"]["review_deadline"]
                + r["ack_review_queue"]["review_paused"]
            )
            if r.get("ack_review_queue") else 0
            for r in datasets
        ),
        "ack_review_earliest_deadline": min(
            (
                r["ack_review_queue"]["earliest_deadline"]
                for r in datasets
                if r.get("ack_review_queue")
                and r["ack_review_queue"]["earliest_deadline"]
            ),
            default=None,
        ),
        "share_links_opened": sum(r["share_links_opened"] for r in datasets),
        "late": sum(1 for r in datasets if r["status"] == "Late"),
        "failing": sum(1 for r in datasets if r["status"] == "Failing"),
        "healthy": sum(1 for r in datasets if r["status"] == "Healthy"),
        "no_data": sum(1 for r in datasets if r["status"] == "No data yet"),
    }
    return {
        "since": since,
        "until": now,
        "window_days": WINDOW_DAYS,
        "datasets": datasets,
        "totals": totals,
    }
