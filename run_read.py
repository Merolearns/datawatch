"""Run read queries (track HY).

Extracted verbatim from dataset_crud.py: listing runs for a
dataset, reading one run with its violations, and the latest
runs across a user's datasets. dataset_crud re-exports every
name here so existing callers are unchanged. run_read is
canonical for patching these functions.
"""

import json

import dbconn
import engine

_connect = dbconn.connect


def list_runs(db_path, dataset_id, limit=20):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.filename, r.score, r.errors, r.warnings,
                   r.acknowledged_warnings, r.total_rows,
                   r.created_at, r.contract_version_id, r.duplicate_of_run_id,
                   v.version_no AS contract_version_no
            FROM runs r
            LEFT JOIN contract_versions v ON v.id = r.contract_version_id
            WHERE r.dataset_id = ?
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (dataset_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def get_run(db_path, run_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT r.id, r.dataset_id, r.filename, r.score, r.errors, r.warnings,
                   r.acknowledged_warnings, r.acknowledgement_excess_warnings,
                   r.acknowledgement_aggregate_excess_warnings,
                   r.acknowledgement_deviation_excess_warnings,
                   r.acknowledgement_aggregate_deviation_excess_warnings,
                   r.total_rows, r.checks_run, r.column_stats_json, r.profile_json,
                   r.source, r.created_at, r.contract_version_id, r.violation_metadata_json,
                   r.content_hash, r.duplicate_of_run_id, r.column_sources_json, r.source_info,
                   v.version_no AS contract_version_no
            FROM runs r
            LEFT JOIN contract_versions v ON v.id = r.contract_version_id
            WHERE r.id = ?
            """,
            (run_id,),
        ).fetchone()
        if not row:
            return None

        result = dict(row)
        sources_json = result.pop("column_sources_json")
        result["column_sources"] = json.loads(sources_json) if sources_json else {}
        result["column_stats"] = json.loads(result.pop("column_stats_json"))
        profile_json = result.pop("profile_json")
        result["profile"] = json.loads(profile_json) if profile_json else None

        vrows = conn.execute(
            """
            SELECT row_no AS row, column_name AS column, rule, severity, message, value, acknowledged, group_value, group_by, rule_fingerprint, deviation, expected
            FROM violations
            WHERE run_id = ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (run_id, engine.MAX_VIOLATIONS),
        ).fetchall()
        result["violations"] = []
        for v in vrows:
            violation = dict(v)
            if violation.pop("acknowledged", 0):
                violation["acknowledged"] = True
            group_value = violation.pop("group_value", None)
            group_by = violation.pop("group_by", None)
            if group_value is not None:
                violation["group"] = group_value
                violation["group_by"] = group_by
            if violation.get("rule_fingerprint") is None:
                violation.pop("rule_fingerprint", None)
            if violation.get("deviation") is None:
                violation.pop("deviation", None)
            if violation.get("expected") is None:
                violation.pop("expected", None)
            result["violations"].append(violation)
        metadata = result.pop("violation_metadata_json")
        if metadata:
            result.update(json.loads(metadata))
            # Guard totals for share/alert/digest surfaces:
            # counts only, never acknowledged values or group
            # names. Older runs derive them from the detail.
            detail = result.get(
                "acknowledgement_excess_detail"
            )
            if detail is not None and (
                "acknowledgement_guard_reasons" not in result
                or "acknowledgement_excess_reasons" not in result
            ):
                precedence, guards = (
                    engine.guard_reason_totals(detail)
                )
                result.setdefault(
                    "acknowledgement_excess_reasons", precedence
                )
                result.setdefault(
                    "acknowledgement_guard_reasons", guards
                )
            result["acknowledgement_guard_disclosure"] = (
                engine.guard_disclosure(detail)
            )
        else:
            # Legacy runs have no metadata. Aggregate in SQLite so reading
            # one cannot materialize an unbounded violation list, while
            # grouped counts and bad rows remain exact.
            total = conn.execute(
                "SELECT COUNT(*) FROM violations WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            grouped = conn.execute(
                """
                SELECT column_name AS column, rule, severity, acknowledged,
                       COUNT(*) AS count
                FROM violations WHERE run_id = ?
                GROUP BY column_name, rule, severity, acknowledged
                ORDER BY count DESC, column_name, rule, severity
                """,
                (run_id,),
            ).fetchall()
            grouped = [
                {
                    **{k: g[k] for k in ("column", "rule", "severity", "count")},
                    **({"acknowledged": True} if g["acknowledged"] else {}),
                }
                for g in grouped
            ]
            bad_rows = conn.execute(
                """
                SELECT DISTINCT row_no FROM violations
                WHERE run_id = ? AND row_no IS NOT NULL
                  AND severity != 'warning'
                ORDER BY row_no LIMIT ?
                """,
                (run_id, engine.MAX_ROWS + 1),
            ).fetchall()
            warning_rows = conn.execute(
                """
                SELECT DISTINCT row_no FROM violations
                WHERE run_id = ? AND row_no IS NOT NULL
                  AND severity = 'warning' AND acknowledged = 0
                ORDER BY row_no LIMIT ?
                """,
                (run_id, engine.MAX_ROWS + 1),
            ).fetchall()
            acknowledged_rows = conn.execute(
                """
                SELECT DISTINCT row_no FROM violations
                WHERE run_id = ? AND row_no IS NOT NULL
                  AND severity = 'warning' AND acknowledged = 1
                ORDER BY row_no LIMIT ?
                """,
                (run_id, engine.MAX_ROWS + 1),
            ).fetchall()
            result.update({
                "violations_total": total,
                "violations_truncated": total > len(result["violations"]),
                "violations_summary": grouped,
                "bad_rows": [row[0] for row in bad_rows],
                "warning_rows": [row[0] for row in warning_rows],
                "acknowledged_warning_rows": [
                    row[0] for row in acknowledged_rows
                ],
            })
        return result

def latest_runs(db_path, user_id, limit=10):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.dataset_id, d.name AS dataset_name, r.filename,
                   r.score, r.errors, r.warnings, r.acknowledged_warnings,
                   r.total_rows, r.created_at
            FROM runs r
            JOIN datasets d ON d.id = r.dataset_id
            WHERE d.user_id = ?
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]
