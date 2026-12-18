"""Weekly report window helpers and funnel definition.

Extracted from events_report.py (track KW). This module is the
patch target for the moved names: patch
events_report_window.<name>, not events_report.<name> or
events.<name>, for leaf-internal resolution; report in
events_report resolves these names through its own re-export
bindings.
"""

import calendar
from datetime import date, datetime, timedelta

import timeutil


def now():
    return timeutil.utc_now_iso()


def retention_cutoff(timestamp=None):
    dt = datetime.fromisoformat(timestamp) if timestamp else timeutil.utc_now()
    month = dt.year * 12 + dt.month - 1 - 13
    year, month = divmod(month, 12)
    cutoff = dt.replace(
        year=year,
        month=month + 1,
        day=min(dt.day, calendar.monthrange(year, month + 1)[1]),
    )
    return cutoff


def week_start(value=None):
    d = date.fromisoformat(value) if value else timeutil.utc_now().date()
    return d - timedelta(days=d.weekday())


FUNNEL = [
    ("page view", ("checker_page_view",)),
    ("checker run completed", ("checker_run_completed",)),
    ("checker download beacon", ("checker_download",)),
    ("signup", ("signup_completed",)),
    ("first contract", ("contract_saved",)),
    ("contract run", ("contract_run",)),
    ("repeat-3", ("contract_repeat_3",)),
    (
        "share opened or second contract",
        ("share_link_opened", "second_contract_created"),
    ),
    ("price stated", ("price_stated",)),
    ("paid pilot", ("paid_pilot_started",)),
]
