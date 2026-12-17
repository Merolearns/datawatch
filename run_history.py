"""Run summaries and retention pruning storage (track FS).

Leaf module extracted from store.py: run source text, previous
run/delivery lookups, run summary aggregates, retention pruning,
and run source purging. Never imports store; store re-exports
every name here so existing callers are unchanged. Patch
run_history for internal calls.
"""

import json
from datetime import datetime, timedelta

import audit as _audit_module
import datasets
import dbconn
import engine
import timeutil

_audit = _audit_module._audit
_connect = dbconn.connect


def get_run_source_text(db_path, run_id):
    """The original CSV text of a run, or None (older runs did not keep it).
    Separate from get_run so normal pages never load up to 5 MB."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT source_csv_text FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        return row["source_csv_text"] if row else None


def run_has_source_text(db_path, run_id) -> bool:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT source_csv_text IS NOT NULL AS has FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        return bool(row and row["has"])


def previous_run(db_path, dataset_id, run_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, total_rows, created_at FROM runs"
            " WHERE dataset_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (dataset_id, run_id),
        ).fetchone()
        return dict(row) if row else None


def previous_delivery(db_path, dataset_id):
    """Latest delivery run (manual, API, or URL fetch) of a dataset.

    Scheduled re-checks are not deliveries and never count here, so a
    re-check of the stored file cannot mask or manufacture a duplicate.
    Returns {id, content_hash, created_at} or None; legacy runs carry
    a NULL hash and can never match.
    """
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, content_hash, created_at FROM runs"
            " WHERE dataset_id = ? AND source IN ('manual', 'api', 'url')"
            " ORDER BY id DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
        return dict(row) if row else None


def _run_summary(conn, row):
    """Exact run aggregates for diffs, without loading the violation list.
    Legacy runs without metadata aggregate in SQLite, like get_run."""
    summary = dict(row)
    metadata = summary.pop("violation_metadata_json")
    if metadata:
        parsed = json.loads(metadata)
        summary["violations_total"] = parsed["violations_total"]
        summary["violations_summary"] = parsed.get("violations_summary", [])
        detail = parsed.get("acknowledgement_excess_detail", [])
        precedence, guards = engine.guard_reason_totals(detail)
        summary["acknowledgement_excess_reasons"] = parsed.get(
            "acknowledgement_excess_reasons", precedence
        )
        summary["acknowledgement_guard_reasons"] = parsed.get(
            "acknowledgement_guard_reasons", guards
        )
    else:
        summary["violations_total"] = conn.execute(
            "SELECT COUNT(*) FROM violations WHERE run_id = ?", (summary["id"],)
        ).fetchone()[0]
        grouped = conn.execute(
            """
            SELECT column_name AS column, rule, severity, acknowledged,
                   COUNT(*) AS count
            FROM violations WHERE run_id = ?
            GROUP BY column_name, rule, severity, acknowledged
            ORDER BY count DESC, column_name, rule, severity
            """,
            (summary["id"],),
        ).fetchall()
        summary["violations_summary"] = [
            {
                **{k: g[k] for k in ("column", "rule", "severity", "count")},
                **({"acknowledged": True} if g["acknowledged"] else {}),
            }
            for g in grouped
        ]
    return summary


_SUMMARY_COLUMNS = (
    "r.id, r.dataset_id, r.filename, r.score, r.errors, r.warnings,"
    " r.acknowledged_warnings, r.acknowledgement_excess_warnings,"
    " r.acknowledgement_aggregate_excess_warnings,"
    " r.acknowledgement_deviation_excess_warnings,"
    " r.acknowledgement_aggregate_deviation_excess_warnings,"
    " r.total_rows, r.checks_run, r.source, r.created_at,"
    " r.contract_version_id, r.violation_metadata_json, r.duplicate_of_run_id,"
    " v.version_no AS contract_version_no"
)
_SUMMARY_FROM = (
    " FROM runs r"
    " LEFT JOIN contract_versions v ON v.id = r.contract_version_id"
)


def previous_run_summary(db_path, dataset_id, run_id):
    """Aggregates of the previous completed run of the dataset, or None.
    Every saved run is completed; rejected files never create one."""
    with _connect(db_path) as conn:
        row = conn.execute(
            f"SELECT {_SUMMARY_COLUMNS}{_SUMMARY_FROM}"
            " WHERE r.dataset_id = ? AND r.id < ? ORDER BY r.id DESC LIMIT 1",
            (dataset_id, run_id),
        ).fetchone()
        return _run_summary(conn, row) if row else None


def run_summaries(db_path, dataset_id, limit=20):
    """Newest run aggregates first, for the runs API diff chain."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT {_SUMMARY_COLUMNS}{_SUMMARY_FROM}"
            " WHERE r.dataset_id = ? ORDER BY r.id DESC LIMIT ?",
            (dataset_id, limit),
        ).fetchall()
        return [_run_summary(conn, row) for row in rows]


def prune_runs(db_path, dataset_id, now=None) -> int:
    """Delete runs beyond the dataset's retention rule, with their violations,
    alerts, and share links. Newest runs (created_at, then id) are kept.
    Returns the count."""
    from datetime import timedelta

    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT workspace_id, retention_max_runs, retention_days"
            " FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if row is None:
            return 0
        if row["retention_max_runs"] is not None:
            ids = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT -1 OFFSET ?",
                (dataset_id, row["retention_max_runs"]),
            ).fetchall()
        elif row["retention_days"] is not None:
            now_dt = datetime.fromisoformat(now) if now else timeutil.utc_now()
            cutoff = (now_dt - timedelta(days=row["retention_days"])).isoformat()
            ids = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ? AND created_at < ?",
                (dataset_id, cutoff),
            ).fetchall()
        else:
            return 0
        ids = [r[0] for r in ids]
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            for table, column in (
                ("violations", "run_id"),
                ("alerts", "run_id"),
                ("share_links", "run_id"),
                ("runs", "id"),
            ):
                conn.execute(f"DELETE FROM {table} WHERE {column} IN ({marks})", chunk)
        if ids:
            _audit(
                conn,
                "retention_pruned",
                f"{len(ids)} runs removed by retention",
                None,
                row["workspace_id"],
                dataset_id,
                runs_deleted=len(ids),
            )
        return len(ids)


def list_retention_dataset_ids(db_path):
    with _connect(db_path) as conn:
        return [
            r[0]
            for r in conn.execute(
                "SELECT id FROM datasets WHERE retention_max_runs IS NOT NULL"
                " OR retention_days IS NOT NULL ORDER BY id"
            )
        ]


def latest_delivery_run(db_path, dataset_id, after_iso, through_iso):
    """Newest real delivery (manual, API, or URL fetch with rows) in the deadline window.
    Scheduled re-checks of a stored file are not deliveries."""
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, source, total_rows, created_at FROM runs
            WHERE dataset_id = ? AND source IN ('manual', 'api', 'url')
              AND total_rows > 0 AND created_at > ? AND created_at <= ?
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (dataset_id, after_iso, through_iso),
        ).fetchone()
        return dict(row) if row else None


def purge_run_sources(db_path, user_id, *, now=None, max_bytes=None):
    if max_bytes is None:
        max_bytes = datasets.MAX_RUN_SOURCE_BYTES_PER_ACCOUNT
    now = now or timeutil.utc_now()
    cutoff = (now - timedelta(days=90)).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE runs SET source_csv_text = NULL"
            " WHERE source_csv_text IS NOT NULL AND created_at < ?",
            (cutoff,),
        )
        conn.execute(
            """
            WITH retained AS (
                SELECT r.id, SUM(LENGTH(CAST(r.source_csv_text AS BLOB))) OVER (
                    ORDER BY r.created_at DESC, r.id DESC ROWS UNBOUNDED PRECEDING
                ) AS retained_bytes
                FROM runs r JOIN datasets d ON r.dataset_id = d.id
                WHERE d.user_id = ? AND r.source_csv_text IS NOT NULL
            )
            UPDATE runs SET source_csv_text = NULL
            WHERE id IN (SELECT id FROM retained WHERE retained_bytes > ?)
            """,
            (user_id, max_bytes),
        )
