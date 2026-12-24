"""Builder dry run against the latest delivery (track RG).

Extracted verbatim from group_rename.py; group_rename re-exports
both names here so existing callers are unchanged, and store
re-exports them onward. Leaf module: imports dbconn, engine, and
group_rename_transitions only; never imports group_rename or
store. The active_group_aliases helper is bound from
group_rename_transitions, its canonical home, so it is the
identical object group_rename re-exports. Patch target for these
functions is group_rename_dry_run.
"""

import dbconn
import engine
import group_rename_transitions as _transitions_module

_connect = dbconn.connect

active_group_aliases = _transitions_module.active_group_aliases


def _latest_run_row(conn, dataset_id):
    return conn.execute(
        "SELECT id, filename, score, errors, warnings,"
        " acknowledged_warnings, total_rows, checks_run, created_at,"
        " source_csv_text FROM runs WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()


@engine.validation_job
def dry_run_latest(db_path, dataset_id, contract):
    """Preview an edited contract against the latest delivery.

    Validates in memory under the same gate as a real run and
    writes nothing: no run, no version, no alert, no
    acknowledgement claim or reactivation. Returns a dict with
    state "ok" (preview result plus the latest run's actual
    result), "no_run", or "source_missing" when the latest run
    kept no source text (purged or never retained). Preview
    warnings count every warning, because saving a changed
    contract reactivates acknowledgements; active rename
    transitions still let either name satisfy presence.
    """
    with _connect(db_path) as conn:
        row = _latest_run_row(conn, dataset_id)
        if row is None:
            return {"state": "no_run"}
        actual = {
            "run_id": row["id"],
            "filename": row["filename"],
            "score": row["score"],
            "errors": row["errors"],
            "warnings": row["warnings"],
            "acknowledged_warnings": row["acknowledged_warnings"],
            "total_rows": row["total_rows"],
            "checks_run": row["checks_run"],
            "created_at": row["created_at"],
        }
        text = row["source_csv_text"]
        if text is None:
            return {"state": "source_missing", "actual": actual}
    rows = engine.parse_csv_text(text)
    result = engine.validate(
        rows,
        contract,
        group_aliases=active_group_aliases(db_path, dataset_id),
    )
    summary = result.get("summary", {})
    preview = {
        "score": result["score"],
        "passed": result["passed"],
        "errors": summary.get("errors", 0),
        "warnings": summary.get("warnings", 0),
        "total_rows": result["total_rows"],
        "checks_run": result["checks_run"],
        "top_groups": (result.get("violations_summary") or [])[:5],
    }
    return {"state": "ok", "actual": actual, "preview": preview}
