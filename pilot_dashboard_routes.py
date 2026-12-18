"""Pilot success dashboard route group (track JH).

Extracted from pilot.py: milestone constants, the dashboard
data builder, and the admin pilots page. pilot.py re-exports
every name here, so existing callers are unchanged. Patch
pilot_dashboard_routes for these names; rebinding them on
pilot does not affect the leaf-internal calls.
"""

from flask import render_template

import support_routes

ADMIN_PAGE_SIZE = support_routes.ADMIN_PAGE_SIZE
_connect = support_routes._connect
_db = support_routes._db
_admin_required = support_routes._admin_required
_page_args = support_routes._page_args


# separate deliveries, 1 report forwarded, 1 stated price or paid
# pilot. First milestone: 10 active pilots, 3 hitting repeat.
MILESTONE_ACTIVE_PILOTS = 10
MILESTONE_REPEAT_PILOTS = 3


def pilot_dashboard(db_path):
    """Pilot criteria from measurement data. Truthful zeros when empty."""
    with _connect(db_path) as conn:
        # pilot_records is owned by events.init_schema; never create
        # a divergent subset schema here.
        pilots = conn.execute(
            "SELECT * FROM pilot_records ORDER BY id"
        ).fetchall() if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='pilot_records'"
        ).fetchone() else []
        pilot_repeat = conn.execute(
            "SELECT COUNT(DISTINCT p.user_id) FROM pilot_records p"
            " JOIN datasets d ON d.user_id = p.user_id"
            " WHERE d.measurement_repeat_3=1 AND p.user_id IS NOT NULL"
        ).fetchone()[0] if pilots and conn.execute(
            "SELECT 1 FROM pragma_table_info('datasets')"
            " WHERE name='measurement_repeat_3'"
        ).fetchone() else 0
        repeat_users = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM datasets"
            " WHERE measurement_repeat_3=1 AND user_id IS NOT NULL"
        ).fetchone()[0] if conn.execute(
            "SELECT 1 FROM pragma_table_info('datasets')"
            " WHERE name='measurement_repeat_3'"
        ).fetchone() else 0
        fix_list_opens = conn.execute(
            "SELECT COUNT(*) FROM measurement_events"
            " WHERE event_type='share_link_opened'"
        ).fetchone()[0] if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='measurement_events'"
        ).fetchone() else 0
    rows = [dict(r) for r in pilots]
    return {
        "pilots": rows,
        "active": sum(1 for r in rows if r.get("stage") != "churned"),
        "repeat_users": repeat_users,
        "pilot_repeat": pilot_repeat,
        "forwarded": sum(
            1 for r in rows
            if r.get("stage") in ("forwarded", "priced", "paid")
        ),
        "stated_price": sum(
            1 for r in rows if r.get("price_response") == "stated"
        ),
        "paid": sum(1 for r in rows if r.get("stage") == "paid"),
        "fix_list_opens": fix_list_opens,
        "milestone_active": MILESTONE_ACTIVE_PILOTS,
        "milestone_repeat": MILESTONE_REPEAT_PILOTS,
    }


@_admin_required
def admin_pilots():
    dash = pilot_dashboard(_db())
    total = len(dash["pilots"])
    page, pages = _page_args(total)
    start = (page - 1) * ADMIN_PAGE_SIZE
    dash["pilots_page"] = dash["pilots"][start:start + ADMIN_PAGE_SIZE]
    return render_template(
        "admin_pilots.html", dash=dash,
        total=total, page=page, pages=pages,
    )


def register(bp):
    """Register the admin pilots route on the pilot blueprint.

    Called from pilot.py at the original definition position
    so route registration order is unchanged.
    """
    bp.add_url_rule("/admin/pilots", view_func=admin_pilots)
