"""Account export per-dataset runs list (track RH).

Leaf module: imports json and export_caps only and never
imports account_export_dataset, account_export_sections,
account_export, or store. account_export_dataset re-exports
_export_runs so existing callers are unchanged; patch the
runs list here, not through account_export_dataset. Caps are
read through export_caps, which stays canonical for patching.
"""

import json

import export_caps


def _export_runs(conn, dataset_id, ranged, offset_of,
                 runs_budget):
    """Runs for one dataset with violation totals folded in;
    returns the rows, the ranged total, and the remaining
    runs budget."""
    r_clause, r_params = ranged("created_at")
    runs_total = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE dataset_id = ?"
        + r_clause,
        (dataset_id, *r_params),
    ).fetchone()[0]
    runs = [
        dict(r)
        for r in conn.execute(
            "SELECT r.id, r.filename, r.score, r.errors, r.warnings,"
            " r.acknowledged_warnings,"
            " r.total_rows, r.checks_run, r.source, r.created_at,"
            " r.duplicate_of_run_id,"
            " r.violation_metadata_json,"
            " (SELECT COUNT(*) FROM violations"
            "  WHERE run_id = r.id)"
            "  AS violations_included,"
            " v.version_no AS contract_version_no"
            " FROM runs r"
            " LEFT JOIN contract_versions v ON v.id = r.contract_version_id"
            " WHERE r.dataset_id = ?"
            + r_clause.replace("created_at", "r.created_at")
            + " ORDER BY r.created_at DESC, r.id DESC"
            " LIMIT ? OFFSET ?",
            (dataset_id, *r_params,
             min(export_caps.EXPORT_MAX_RUNS_PER_DATASET, runs_budget),
             offset_of("runs")),
        )
    ][::-1]
    runs_budget -= len(runs)
    for run in runs:
        metadata = json.loads(
            run.pop("violation_metadata_json") or "{}"
        )
        run["violations_total"] = metadata.get(
            "violations_total",
            run["violations_included"],
        )
        run["violations_truncated"] = bool(
            metadata.get("violations_truncated")
        ) or (
            run["violations_total"]
            > run["violations_included"]
        )
    return runs, runs_total, runs_budget
