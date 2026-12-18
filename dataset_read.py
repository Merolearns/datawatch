"""Dataset read queries (track JO).

Extracted verbatim from dataset_crud.py: listing a user's
datasets, the dashboard health overview rows, and reading one
dataset with its contract. dataset_crud re-exports every name
here so existing callers are unchanged. dataset_read is
canonical for patching these functions.
"""

import json

import dbconn
from acks import _is_sample_contract, _is_sample_contract_json

_connect = dbconn.connect


def list_datasets(db_path, user_id):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                d.id,
                d.name,
                d.created_at,
                d.archived_at,
                d.contract_json,
                COUNT(r.id) AS run_count,
                (
                    SELECT r2.score
                    FROM runs r2
                    WHERE r2.dataset_id = d.id
                    ORDER BY r2.created_at DESC, r2.id DESC
                    LIMIT 1
                ) AS last_score
            FROM datasets d
            LEFT JOIN runs r ON r.dataset_id = d.id
            WHERE d.user_id = ?
            GROUP BY d.id
            ORDER BY d.created_at DESC
            """,
            (user_id,),
        ).fetchall()
        datasets = []
        for row in rows:
            dataset = dict(row)
            dataset["is_sample"] = _is_sample_contract_json(
                dataset.pop("contract_json")
            )
            datasets.append(dataset)
        return datasets


def dataset_health(db_path, user_id):
    """One bounded query for the dashboard health overview.

    Every per-dataset fact is a correlated subquery on an indexed
    column (runs and alerts by dataset_id/created_at, schedules and
    settings by primary key), so the cost stays flat per dataset no
    matter how much run history exists. Status words are computed in
    health.py from these stored facts.
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                d.id,
                d.name,
                d.created_at,
                d.archived_at,
                d.contract_json,
                (SELECT COUNT(*) FROM runs r WHERE r.dataset_id = d.id)
                    AS run_count,
                (SELECT r2.score FROM runs r2 WHERE r2.dataset_id = d.id
                 ORDER BY r2.created_at DESC, r2.id DESC LIMIT 1)
                    AS last_score,
                (SELECT r3.errors FROM runs r3 WHERE r3.dataset_id = d.id
                 ORDER BY r3.created_at DESC, r3.id DESC LIMIT 1)
                    AS last_errors,
                (SELECT r3w.warnings FROM runs r3w WHERE r3w.dataset_id = d.id
                 ORDER BY r3w.created_at DESC, r3w.id DESC LIMIT 1)
                    AS last_warnings,
                (SELECT r3a.acknowledged_warnings FROM runs r3a
                 WHERE r3a.dataset_id = d.id
                 ORDER BY r3a.created_at DESC, r3a.id DESC LIMIT 1)
                    AS last_acknowledged_warnings,
                (SELECT MAX(r4.created_at) FROM runs r4
                 WHERE r4.dataset_id = d.id) AS last_run_at,
                (SELECT MAX(r5.created_at) FROM runs r5
                 WHERE r5.dataset_id = d.id
                   AND r5.source IN ('manual', 'api', 'url')
                   AND r5.total_rows > 0) AS last_delivery_at,
                (SELECT r6.duplicate_of_run_id FROM runs r6
                 WHERE r6.dataset_id = d.id
                   AND r6.source IN ('manual', 'api', 'url')
                 ORDER BY r6.created_at DESC, r6.id DESC LIMIT 1)
                    AS last_duplicate_of_run_id,
                (SELECT COUNT(*) FROM alerts a
                 WHERE a.dataset_id = d.id AND a.acknowledged = 0)
                    AS open_alerts,
                sc.enabled AS schedule_enabled,
                sc.interval_minutes AS schedule_interval_minutes,
                sc.next_run_at AS schedule_next_run_at,
                ds.freshness_time,
                ds.freshness_utc_offset_minutes,
                (SELECT GROUP_CONCAT(tag, ',') FROM (
                     SELECT tag FROM dataset_tags
                     WHERE dataset_id = d.id ORDER BY tag))
                    AS tags_csv
            FROM datasets d
            LEFT JOIN schedules sc ON sc.dataset_id = d.id
            LEFT JOIN dataset_settings ds ON ds.dataset_id = d.id
            WHERE d.user_id = ?
            """,
            (user_id,),
        ).fetchall()
        health_rows = []
        for row in rows:
            entry = dict(row)
            entry["is_sample"] = _is_sample_contract_json(
                entry.pop("contract_json")
            )
            entry["schedule_enabled"] = bool(entry["schedule_enabled"])
            tags_csv = entry.pop("tags_csv")
            entry["tags"] = tags_csv.split(",") if tags_csv else []
            health_rows.append(entry)
        return health_rows


def get_dataset(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT d.id, d.user_id, d.name, d.contract_json, d.created_at,"
            " d.pattern_blocked, d.workspace_id, d.current_contract_version_id,"
            " v.version_no AS current_contract_version_no,"
            " d.retention_max_runs, d.retention_days, d.ack_aggregate_cap,"
            " d.ack_aggregate_deviation_cap, d.archived_at"
            " FROM datasets d"
            " LEFT JOIN contract_versions v ON v.id = d.current_contract_version_id"
            " WHERE d.id = ?",
            (dataset_id,),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["contract"] = json.loads(result.pop("contract_json"))
        result["is_sample"] = _is_sample_contract(result["contract"])
        result["pattern_blocked"] = bool(result.get("pattern_blocked", 0))
        return result
