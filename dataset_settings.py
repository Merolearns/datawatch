"""Dataset settings storage (track QC).

Leaf module extracted from users_settings.py; users_settings re-exports
every name here so existing callers (through store) are unchanged.
Patch this module for internal calls.
"""

import dbconn
import timeutil

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso

SETTINGS_FIELDS = (
    "source_url",
    "source_header_name",
    "source_header_value",
    "source_header_host",
    "webhook_url",
    "freshness_time",
    "freshness_utc_offset_minutes",
    "row_count_change_pct",
    "email_alerts",
    "expected_interval_days",
)

def get_dataset_settings(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM dataset_settings WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
    result = {field: None for field in SETTINGS_FIELDS}
    result["email_alerts"] = 0
    if row:
        result.update({field: row[field] for field in SETTINGS_FIELDS})
    result["email_alerts"] = 1 if result["email_alerts"] else 0
    return result

def upsert_dataset_settings(db_path, dataset_id, settings):
    values = [settings.get(field) for field in SETTINGS_FIELDS]
    # Partial settings dicts are valid callers; email_alerts is NOT NULL.
    values[SETTINGS_FIELDS.index("email_alerts")] = (
        1 if settings.get("email_alerts") else 0
    )
    with _connect(db_path) as conn:
        conn.execute(
            f"""
            INSERT INTO dataset_settings (dataset_id, {", ".join(SETTINGS_FIELDS)}, updated_at)
            VALUES (?, {", ".join("?" for _ in SETTINGS_FIELDS)}, ?)
            ON CONFLICT(dataset_id) DO UPDATE SET
                {", ".join(f"{f} = excluded.{f}" for f in SETTINGS_FIELDS)},
                updated_at = excluded.updated_at
            """,
            (dataset_id, *values, _utc_now()),
        )

def list_freshness_settings(db_path):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.dataset_id, s.freshness_time, s.freshness_utc_offset_minutes,
                   d.name, d.created_at
            FROM dataset_settings s JOIN datasets d ON d.id = s.dataset_id
            WHERE s.freshness_time IS NOT NULL
              AND d.archived_at IS NULL
            """
        ).fetchall()
        return [dict(row) for row in rows]
