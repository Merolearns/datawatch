"""Quotas, schedules, alert rules, digest rows, and alerts.

Dataset and run CRUD moved to dataset_crud.py (track GC) and is
re-exported here so existing callers are unchanged. datasets is
canonical for patching the quota constants; dataset_crud is
canonical for patching _utc_now in the CRUD slice.
"""

import json
import sqlite3
from datetime import datetime

import audit as _audit_module
import dbconn
import engine
import events
import timeutil
from acks import _is_sample_contract_json

_audit = _audit_module._audit
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


# Per-account aggregate quotas (beta defaults, generous on purpose).
# They block new growth only: existing data over a quota is grandfathered
# and never deleted by quota enforcement. Rationale: 100 datasets covers
# an agency book of clients; 10,000 stored runs is over a year of hourly
# checks on one dataset; retained source text is capped at 250 MB total
# (run sources already purge to 100 MB, leaving 150 MB of last-file
# copies, about 30 maximum-size files) so one account cannot fill the
# shared disk.
MAX_DATASETS_PER_ACCOUNT = 100
MAX_RUNS_PER_ACCOUNT = 10_000
MAX_SOURCE_BYTES_PER_ACCOUNT = 250_000_000
MAX_RUN_SOURCE_BYTES_PER_ACCOUNT = 100_000_000


class QuotaExceeded(ValueError):
    """A per-account aggregate quota blocks new growth. Existing data is
    untouched; the message tells the user how to get back under quota."""


def _personal_workspace_id(conn, user_id) -> int:
    """The user's personal workspace, created with owner membership if missing."""
    row = conn.execute(
        "SELECT id FROM workspaces WHERE owner_user_id = ? ORDER BY id LIMIT 1",
        (user_id,),
    ).fetchone()
    if row:
        return row[0]
    now = _utc_now()
    workspace_id = conn.execute(
        "INSERT INTO workspaces (owner_user_id, name, created_at) VALUES (?, 'Personal', ?)",
        (user_id, now),
    ).lastrowid
    conn.execute(
        "INSERT OR IGNORE INTO workspace_members (workspace_id, user_id, role, created_at)"
        " VALUES (?, ?, 'owner', ?)",
        (workspace_id, user_id, now),
    )
    return workspace_id


def _check_dataset_quota(conn, user_id) -> None:
    count = conn.execute(
        "SELECT COUNT(*) FROM datasets WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    if count >= MAX_DATASETS_PER_ACCOUNT:
        raise QuotaExceeded(
            f"Dataset limit reached ({MAX_DATASETS_PER_ACCOUNT} per account "
            "during beta). Delete a dataset you no longer need, then try again."
        )


def _account_run_count(conn, user_id) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM runs r JOIN datasets d ON d.id = r.dataset_id"
        " WHERE d.user_id = ?",
        (user_id,),
    ).fetchone()[0]


def _check_run_quota(conn, user_id) -> None:
    if _account_run_count(conn, user_id) >= MAX_RUNS_PER_ACCOUNT:
        raise QuotaExceeded(
            f"Stored run limit reached ({MAX_RUNS_PER_ACCOUNT:,} runs per "
            "account during beta). Set a retention rule on a dataset or "
            "delete an old dataset, then run again. Existing runs are kept."
        )


def check_run_quota(db_path, user_id) -> None:
    """Raise QuotaExceeded when the account may not store another run.
    Checked before validation so a blocked run wastes no work; save_run
    re-checks inside its transaction."""
    with _connect(db_path) as conn:
        _check_run_quota(conn, user_id)


def _source_bytes(conn, user_id) -> tuple[int, int]:
    """(run source bytes, last-file copy bytes) retained for the account."""
    run_bytes = conn.execute(
        "SELECT COALESCE(SUM(LENGTH(CAST(r.source_csv_text AS BLOB))), 0)"
        " FROM runs r JOIN datasets d ON d.id = r.dataset_id"
        " WHERE d.user_id = ? AND r.source_csv_text IS NOT NULL",
        (user_id,),
    ).fetchone()[0]
    last_bytes = conn.execute(
        "SELECT COALESCE(SUM(LENGTH(CAST(last_csv_text AS BLOB))), 0)"
        " FROM datasets WHERE user_id = ? AND last_csv_text IS NOT NULL",
        (user_id,),
    ).fetchone()[0]
    return run_bytes, last_bytes


def check_source_quota(db_path, dataset_id, user_id, new_text) -> None:
    """Raise QuotaExceeded when storing this file would grow the account
    past its retained-source cap. Run sources purge to
    MAX_RUN_SOURCE_BYTES_PER_ACCOUNT after every run, so the projected
    total is that purge ceiling plus the last-file copies after this
    file replaces the dataset's previous copy. A run that shrinks the
    total is always allowed, even for a grandfathered account."""
    new_bytes = len(new_text.encode("utf-8"))
    with _connect(db_path) as conn:
        _run_bytes, last_bytes = _source_bytes(conn, user_id)
        row = conn.execute(
            "SELECT LENGTH(CAST(last_csv_text AS BLOB)) FROM datasets"
            " WHERE id = ? AND user_id = ?",
            (dataset_id, user_id),
        ).fetchone()
        replaced = row[0] if row and row[0] is not None else 0
    projected_last = last_bytes - replaced + new_bytes
    projected_total = MAX_RUN_SOURCE_BYTES_PER_ACCOUNT + projected_last
    if (
        projected_total > MAX_SOURCE_BYTES_PER_ACCOUNT
        and projected_last > last_bytes
    ):
        raise QuotaExceeded(
            "Stored file limit reached "
            f"({MAX_SOURCE_BYTES_PER_ACCOUNT // 1_000_000} MB of retained "
            "source files per account during beta). Delete a dataset you "
            "no longer need or check a smaller file, then try again. "
            "Existing files are kept."
        )

# Track GC: dataset and run CRUD lives in dataset_crud.py;
# re-exported here so every existing caller is unchanged. The
# quota helpers above are wired into the leaf so patching the
# quota constants in this module keeps biting.
import dataset_crud as _dataset_crud_module

_dataset_crud_module._check_dataset_quota = _check_dataset_quota
_dataset_crud_module._check_run_quota = _check_run_quota
_dataset_crud_module._personal_workspace_id = _personal_workspace_id
_insert_dataset = _dataset_crud_module._insert_dataset
create_dataset = _dataset_crud_module.create_dataset
create_dataset_once = _dataset_crud_module.create_dataset_once
list_datasets = _dataset_crud_module.list_datasets
dataset_health = _dataset_crud_module.dataset_health
get_dataset = _dataset_crud_module.get_dataset
set_pattern_blocked = _dataset_crud_module.set_pattern_blocked
is_pattern_blocked = _dataset_crud_module.is_pattern_blocked
save_run = _dataset_crud_module.save_run
list_runs = _dataset_crud_module.list_runs
get_run = _dataset_crud_module.get_run
latest_runs = _dataset_crud_module.latest_runs
set_last_csv = _dataset_crud_module.set_last_csv
get_last_csv = _dataset_crud_module.get_last_csv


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


def recent_deliveries(db_path, dataset_id, limit=30):
    """Newest real deliveries (manual/API/URL runs with rows), for
    threshold suggestions. Scheduled re-checks never count."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT score, errors, created_at FROM runs
            WHERE dataset_id = ?
              AND source IN ('manual', 'api', 'url')
              AND total_rows > 0
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (dataset_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def digest_rows(db_path, user_id, since_iso):
    """Per-dataset weekly aggregates in one bounded query.

    Every fact is a correlated subquery on indexed dataset_id columns,
    like dataset_health. A delivery is a manual/API/URL run with rows
    created after since_iso. Share links opened counts distinct links
    whose most recent open falls in the window (open_count itself is
    cumulative, so individual opens in the window are not knowable).
    """
    delivery = """
        r.dataset_id = d.id
        AND r.source IN ('manual', 'api', 'url')
        AND r.total_rows > 0
        AND r.created_at > ?
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT
                d.id,
                d.name,
                d.contract_json,
                (SELECT COUNT(*) FROM runs r WHERE {delivery})
                    AS deliveries,
                (SELECT AVG(r.score) FROM runs r WHERE {delivery})
                    AS avg_score,
                (SELECT r.score FROM runs r WHERE {delivery}
                 ORDER BY r.created_at ASC, r.id ASC LIMIT 1)
                    AS first_score,
                (SELECT r.score FROM runs r WHERE {delivery}
                 ORDER BY r.created_at DESC, r.id DESC LIMIT 1)
                    AS last_score,
                (SELECT MAX(r.created_at) FROM runs r WHERE {delivery})
                    AS last_delivery_at,
                (SELECT COALESCE(SUM(r.warnings), 0) FROM runs r
                 WHERE {delivery})
                    AS warnings_total,
                (SELECT COALESCE(SUM(r.acknowledged_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledged_warnings_total,
                (SELECT COALESCE(
                    SUM(r.acknowledgement_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_aggregate_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_aggregate_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_deviation_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_deviation_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_aggregate_deviation_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_aggregate_deviation_excess_total,
                (SELECT COUNT(*) FROM alerts a
                 WHERE a.dataset_id = d.id AND a.created_at > ?)
                    AS alerts_fired,
                (SELECT COUNT(*) FROM share_links sl
                 JOIN runs sr ON sr.id = sl.run_id
                 WHERE sr.dataset_id = d.id
                   AND sl.last_opened_at IS NOT NULL
                   AND sl.last_opened_at > ?)
                    AS share_links_opened
            FROM datasets d
            WHERE d.user_id = ?
            """,
            (since_iso,) * 13 + (user_id,),
        ).fetchall()
        result = []
        for row in rows:
            entry = dict(row)
            entry["is_sample"] = _is_sample_contract_json(
                entry.pop("contract_json")
            )
            entry["acknowledgement_excess_reasons"] = {}
            entry["acknowledgement_guard_reasons"] = {}
            entry["acknowledgement_guard_derived_runs"] = 0
            result.append(entry)
        # Guard totals across the window's deliveries, from
        # the stored excess detail (counts only). Only runs
        # with excess carry detail, so this stays small.
        by_id = {entry["id"]: entry for entry in result}
        detail_rows = conn.execute(
            """
            SELECT r.dataset_id, r.violation_metadata_json
            FROM runs r
            JOIN datasets d ON d.id = r.dataset_id
            WHERE d.user_id = ?
              AND r.source IN ('manual', 'api', 'url')
              AND r.total_rows > 0
              AND r.created_at > ?
              AND r.acknowledgement_excess_warnings > 0
              AND r.violation_metadata_json IS NOT NULL
            """,
            (user_id, since_iso),
        ).fetchall()
        for dataset_id, metadata_json in detail_rows:
            entry = by_id.get(dataset_id)
            if entry is None:
                continue
            try:
                detail = json.loads(metadata_json).get(
                    "acknowledgement_excess_detail", []
                )
            except (TypeError, ValueError):
                continue
            precedence, guards = engine.guard_reason_totals(
                detail
            )
            # Older runs stored excess detail before guard
            # reasons existed. Each such excess warning
            # demonstrably fired at least its precedence
            # guard, so the precedence counts are a floor for
            # the guard counts: derive that floor from the
            # stored detail (never recomputed from raw
            # files) and label the run derived, so the
            # digest can say these guard counts are a
            # minimum, not exact.
            derived = False
            for item in detail or []:
                reasons = item.get("reasons") or {}
                if reasons and "guard_reasons" not in item:
                    derived = True
                    for reason, count in reasons.items():
                        if count:
                            guards[reason] = (
                                guards.get(reason, 0) + count
                            )
            if derived:
                entry[
                    "acknowledgement_guard_derived_runs"
                ] += 1
            for target, totals in (
                (
                    entry["acknowledgement_excess_reasons"],
                    precedence,
                ),
                (
                    entry["acknowledgement_guard_reasons"],
                    guards,
                ),
            ):
                for reason, count in totals.items():
                    target[reason] = (
                        target.get(reason, 0) + count
                    )
        for entry in result:
            for key in (
                "acknowledgement_excess_reasons",
                "acknowledgement_guard_reasons",
            ):
                entry[key] = {
                    reason: entry[key][reason]
                    for reason in engine.GUARD_REASON_ORDER
                    if reason in entry[key]
                }
        return result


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
