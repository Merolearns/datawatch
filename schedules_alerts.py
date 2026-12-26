"""Schedules and alert rules storage (track FY).

Extracted verbatim from datasets.py: per-dataset check schedules
and alert rule thresholds. datasets re-exports every name here so
existing callers are unchanged. schedules_alerts is canonical for
patching _utc_now for these functions. The alerts inbox (create,
list, unread count, acknowledge) lives in alerts_inbox.py (track
TC) and is re-exported here; the leaf resolves _connect and
_utc_now through this module at call time, so the patch seams
above govern it exactly as before.
"""

from datetime import datetime

import dbconn
import timeutil
from alerts_inbox import (  # noqa: F401  (re-exported)
    acknowledge_alert,
    create_alert,
    list_alerts,
    unread_alert_count,
)

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


def upsert_schedule(db_path, dataset_id, interval_minutes, enabled):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, next_run_at FROM schedules WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
        if row is None:
            next_run_at = None
            if enabled:
                next_run_at = _add_minutes(_utc_now(), interval_minutes)
            cur = conn.execute(
                """
                INSERT INTO schedules
                (dataset_id, interval_minutes, enabled, next_run_at)
                VALUES (?, ?, ?, ?)
                """,
                (dataset_id, interval_minutes, 1 if enabled else 0, next_run_at),
            )
            schedule_id = cur.lastrowid
        else:
            schedule_id = row["id"]
            next_run_at = row["next_run_at"]
            if enabled and next_run_at is None:
                next_run_at = _add_minutes(_utc_now(), interval_minutes)
            conn.execute(
                """
                UPDATE schedules
                SET interval_minutes = ?, enabled = ?, next_run_at = ?
                WHERE id = ?
                """,
                (interval_minutes, 1 if enabled else 0, next_run_at, schedule_id),
            )
    return get_schedule(db_path, dataset_id)

def _add_minutes(iso, minutes):
    from datetime import timedelta

    when = datetime.fromisoformat(iso)
    return (when + timedelta(minutes=minutes)).isoformat()

def get_schedule(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, dataset_id, interval_minutes, enabled, last_run_at, next_run_at
            FROM schedules WHERE dataset_id = ?
            """,
            (dataset_id,),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        return result

def list_due_schedules(db_path, now_iso):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.dataset_id, s.interval_minutes, s.enabled,
                   s.last_run_at, s.next_run_at
            FROM schedules s
            JOIN datasets d ON d.id = s.dataset_id
            WHERE s.enabled = 1 AND d.archived_at IS NULL
              AND (s.next_run_at IS NULL OR s.next_run_at <= ?)
            ORDER BY s.next_run_at ASC, s.id ASC
            """,
            (now_iso,),
        ).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["enabled"] = bool(result["enabled"])
            results.append(result)
        return results

def touch_schedule(db_path, schedule_id, last_run_at, next_run_at):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE schedules SET last_run_at = ?, next_run_at = ? WHERE id = ?",
            (last_run_at, next_run_at, schedule_id),
        )

def set_alert_rules(
    db_path, dataset_id, score_below, errors_above, warnings_above=None
):
    """warnings_above None (the default) means warnings never alert."""
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO alert_rules
                (dataset_id, score_below, errors_above, warnings_above)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(dataset_id) DO UPDATE SET
                score_below = excluded.score_below,
                errors_above = excluded.errors_above,
                warnings_above = excluded.warnings_above
            """,
            (dataset_id, score_below, errors_above, warnings_above),
        )

def get_alert_rules(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT score_below, errors_above, warnings_above"
            " FROM alert_rules WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
        if not row:
            return {
                "score_below": None,
                "errors_above": None,
                "warnings_above": None,
            }
        return {
            "score_below": row["score_below"],
            "errors_above": row["errors_above"],
            "warnings_above": row["warnings_above"],
        }
