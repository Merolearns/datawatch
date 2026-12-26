"""Alerts inbox storage (track TC).

Extracted verbatim from schedules_alerts.py: creating an alert
(with its measurement event), listing a user's alerts, the unread
count, and acknowledging an alert. schedules_alerts re-exports
every name here so existing callers are unchanged, and datasets
and store re-export them onward.

The connection factory and the clock resolve through the
schedules_alerts module object at call time, so patching
schedules_alerts._connect or schedules_alerts._utc_now governs
these functions exactly as before; patch alerts_inbox for the
bodies themselves. The moved functions pickle under the
alerts_inbox path, which did not exist before; old-path pickles
resolve via the re-export, and no persisted function pickles are
known in the app.
"""

import sqlite3

import events
from acks import _is_sample_contract_json


def _connect(db_path):
    return _schedules_alerts._connect(db_path)


def _utc_now():
    return _schedules_alerts._utc_now()


def create_alert(db_path, dataset_id, run_id, rule, message, dedupe_key=None):
    """Returns the new alert id, or None when dedupe_key already exists."""
    with _connect(db_path) as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO alerts
                (dataset_id, run_id, rule, message, created_at, dedupe_key)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (dataset_id, run_id, rule, message, _utc_now(), dedupe_key),
            )
        except sqlite3.IntegrityError:
            if dedupe_key is None:
                raise
            return None
        dataset = conn.execute(
            "SELECT contract_json FROM datasets WHERE id = ?", (dataset_id,)
        ).fetchone()
        if not (dataset and _is_sample_contract_json(dataset["contract_json"])):
            with events.isolated(conn):
                events.record(
                    conn,
                    "alert_fired",
                    {
                        "rule_kind": rule
                        if rule in events.ENUMS["rule_kind"]
                        else "other"
                    },
                    dataset_id=dataset_id,
                )
        return cur.lastrowid

def list_alerts(db_path, user_id, limit=50):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT a.id, a.dataset_id, a.run_id, a.rule, a.message,
                   a.created_at, a.acknowledged, d.name AS dataset_name
            FROM alerts a
            JOIN datasets d ON d.id = a.dataset_id
            WHERE d.user_id = ?
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["acknowledged"] = bool(result["acknowledged"])
            results.append(result)
        return results

def unread_alert_count(db_path, user_id) -> int:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n FROM alerts a
            JOIN datasets d ON d.id = a.dataset_id
            WHERE d.user_id = ? AND a.acknowledged = 0
            """,
            (user_id,),
        ).fetchone()
        return row["n"]

def acknowledge_alert(db_path, alert_id, user_id) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE alerts SET acknowledged = 1
            WHERE id = ? AND dataset_id IN (
                SELECT id FROM datasets WHERE user_id = ?
            )
            """,
            (alert_id, user_id),
        )
        return cur.rowcount > 0


# Bottom import, do not move: the leaf resolves the connection
# factory and the clock through the schedules_alerts module object
# at call time, and schedules_alerts imports this leaf at its top
# for the re-exports, so this import must run after the function
# definitions above.
import schedules_alerts as _schedules_alerts  # noqa: E402
