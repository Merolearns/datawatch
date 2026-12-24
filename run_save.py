"""Run save (track OQ).

Extracted from dataset_crud.py: the save_run body lives here.
dataset_crud.save_run is a thin wrapper that passes its current
_check_run_quota and _utc_now globals into this module's
save_run at call time, so the datasets wiring keeps biting
exactly as before: patching datasets.MAX_*,
dataset_crud._check_run_quota, dataset_crud._utc_now, or
dataset_crud._connect still governs every save. Globals
audit of the moved body: it touches only json, engine, and
events (the same module objects dataset_crud bound, so
attribute patching on them governs identically), the acks
sample-contract helper (the identical object, never patched
through dataset_crud), and the three injected collaborators
above. The leaf fails closed: called directly without the
quota checker, it raises instead of saving. Patch targets: patch run_save.save_run
for the save body (the wrapper calls through this module
object), and dataset_crud._check_run_quota for run quota
behavior. dataset_crud stays canonical for patching _utc_now;
this module binds the same timeutil.utc_now_iso object.
"""

import json

import dbconn
import engine
import events
import timeutil
from acks import _is_sample_contract_json

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


def _unwired_quota_helper(*args, **kwargs):
    raise RuntimeError(
        "run_save quota helper is passed by dataset_crud at "
        "call time; call dataset_crud.save_run instead"
    )


def save_run(
    db_path,
    dataset_id,
    filename,
    result,
    profile=None,
    source="manual",
    contract_version_id=None,
    source_csv_text=None,
    on_save=None,
    content_hash=None,
    duplicate_of_run_id=None,
    *,
    check_run_quota=_unwired_quota_helper,
    utc_now=None,
    connect=None,
) -> int:
    """contract_version_id pins the contract the run validated; when it is
    not given, the dataset's current version at save time is pinned."""
    summary = result.get("summary", {})
    errors = summary.get("errors", 0)
    warnings = summary.get("warnings", 0)
    acknowledged_warnings = result.get("acknowledged_warnings", 0)
    excess_warnings = result.get("acknowledgement_excess_warnings", 0)
    aggregate_excess = result.get(
        "acknowledgement_aggregate_excess_warnings", 0
    )
    deviation_excess = result.get(
        "acknowledgement_deviation_excess_warnings", 0
    )
    aggregate_deviation_excess = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    metadata = engine.violation_metadata(result)
    if len(result.get("violations", [])) > engine.MAX_VIOLATIONS:
        metadata["violations_truncated"] = True

    with (connect or _connect)(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute(
            "SELECT user_id, current_contract_version_id, contract_json"
            " FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if owner is not None:
            check_run_quota(conn, owner["user_id"])
        if contract_version_id is None:
            contract_version_id = owner["current_contract_version_id"] if owner else None
        cur = conn.execute(
            """
            INSERT INTO runs
            (dataset_id, filename, score, errors, warnings, acknowledged_warnings, acknowledgement_excess_warnings, acknowledgement_aggregate_excess_warnings, acknowledgement_deviation_excess_warnings, acknowledgement_aggregate_deviation_excess_warnings, total_rows, checks_run, column_stats_json, profile_json, source, created_at, contract_version_id, source_csv_text, violation_metadata_json, content_hash, duplicate_of_run_id, column_sources_json, source_info)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dataset_id,
                engine.shorten(filename, engine.MAX_FILENAME),
                result["score"],
                errors,
                warnings,
                acknowledged_warnings,
                excess_warnings,
                aggregate_excess,
                deviation_excess,
                aggregate_deviation_excess,
                result["total_rows"],
                result["checks_run"],
                json.dumps(result["column_stats"]),
                json.dumps(profile) if profile is not None else None,
                source,
                (utc_now or _utc_now)(),
                contract_version_id,
                source_csv_text,
                json.dumps(metadata),
                content_hash,
                duplicate_of_run_id,
                json.dumps(result["column_sources"])
                if result.get("column_sources")
                else None,
                result.get("source_info"),
            ),
        )
        run_id = cur.lastrowid

        for v in result.get("violations", [])[:engine.MAX_VIOLATIONS]:
            conn.execute(
                """
                INSERT INTO violations
                (run_id, row_no, column_name, rule, severity, message, value, acknowledged, group_value, group_by, rule_fingerprint, deviation, expected)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    v.get("row"),
                    v.get("column"),
                    v["rule"],
                    v["severity"],
                    engine.shorten(v["message"]),
                    engine.shorten(v.get("value")),
                    1 if v.get("acknowledged") else 0,
                    engine.shorten(v.get("group")),
                    v.get("group_by"),
                    v.get("rule_fingerprint"),
                    v.get("deviation"),
                    v.get("expected"),
                ),
            )

        timestamp = conn.execute(
            "SELECT created_at FROM runs WHERE id=?", (run_id,)
        ).fetchone()[0]
        if not (owner and _is_sample_contract_json(owner["contract_json"])):
            with events.isolated(conn):
                events.contract_run(conn, dataset_id, result, source, timestamp)
        if on_save is not None:
            on_save(conn, run_id, result)
        return run_id
