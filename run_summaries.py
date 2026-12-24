"""Run summary aggregates (track QO).

Leaf module extracted from run_history.py: the exact run aggregate
builder (_run_summary), its shared SELECT fragments, and the two
summary readers (previous_run_summary, run_summaries). Never
imports run_history; run_history re-exports every name here so
existing callers, including store's re-export chain, are unchanged.
Patch run_summaries for internal calls.
"""

import json

import dbconn
import engine

_connect = dbconn.connect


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
