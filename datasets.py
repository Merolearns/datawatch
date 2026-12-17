"""Datasets, runs, schedules, and alerts storage (track FF).

Extracted verbatim from store.py: per-account quotas, dataset and
run CRUD, schedules, alert rules, digest rows, and alerts. store
re-exports every name here so existing callers are unchanged.
datasets is canonical for patching the quota constants and
_utc_now.
"""

import json
import sqlite3
from datetime import datetime

import audit as _audit_module
import dbconn
import engine
import events
import timeutil
from acks import _is_sample_contract, _is_sample_contract_json
from secret_tokens import (
    _claim_create_token,
    _create_fingerprint_candidates,
    _record_create_token,
)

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


def _insert_dataset(
    conn,
    user_id,
    name,
    contract,
    actor_user_id,
    event_type,
    change_summary="Initial version",
    pattern_blocked=False,
    **metadata,
) -> int:
    engine.validate_contract(contract, name=name)
    _check_dataset_quota(conn, user_id)
    workspace_id = _personal_workspace_id(conn, user_id)
    contract_json = json.dumps(contract)
    now = _utc_now()
    dataset_id = conn.execute(
        "INSERT INTO datasets (user_id, name, contract_json, created_at, workspace_id,"
        " pattern_blocked) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, name, contract_json, now, workspace_id, pattern_blocked),
    ).lastrowid
    version_id = conn.execute(
        "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
        " created_by_user_id, change_summary, created_at) VALUES (?, 1, ?, ?, ?, ?)",
        (dataset_id, contract_json, actor_user_id, change_summary, now),
    ).lastrowid
    conn.execute(
        "UPDATE datasets SET current_contract_version_id = ? WHERE id = ?",
        (version_id, dataset_id),
    )
    is_sample = _is_sample_contract(contract)
    if is_sample:
        metadata = {**metadata, "sample": True}
    _audit(
        conn,
        event_type,
        "Contract version 1 created",
        actor_user_id,
        workspace_id,
        dataset_id,
        version_no=1,
        column_count=len(contract.get("columns", [])),
        **metadata,
    )
    if not is_sample:
        # A sample is onboarding help, not activation. It must not take
        # the account's first-contract milestone or inflate the funnel.
        with events.isolated(conn):
            events.contract_saved(
                conn, user_id, dataset_id, clone=event_type == "contract_cloned"
            )
    return dataset_id


def create_dataset(db_path, user_id, name, contract) -> int:
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _insert_dataset(
            conn, user_id, name, contract, user_id, "contract_created"
        )



def create_dataset_once(db_path, user_id, name, contract, token,
                        kind="builder", secret=None, previous_secret="",
                        key_id=None, previous_key_id=None,
                        now=None):
    """Create a dataset at most once per form token.

    Returns (dataset_id, state) where state is "created",
    "replay", "mismatch", or "gone". A double submit, or a
    retry after the success response was lost, replays to the
    dataset the first submit created instead of making a
    second copy. A retry whose fields were edited since the
    first save is a mismatch: nothing is created or changed,
    so the caller can show the edited values back with an
    explicit choice. If the original dataset was deleted,
    the state is gone and nothing is recreated automatically.
    Token claim, dataset creation, and quota consumption share
    one immediate transaction, so concurrent submits cannot
    both create; validation and quota failures happen before
    or roll back with the claim, so they never burn the token.
    The fingerprint carries the form kind (except the builder,
    whose original fingerprint shape is kept so in-flight
    tokens still replay), so a token from one form can never
    replay as another.
    """
    if not token:
        return create_dataset(db_path, user_id, name, contract), "created"
    payload = {"name": name, "contract": contract}
    if kind != "builder":
        payload = {"kind": kind, **payload}
    fingerprint, candidates = _create_fingerprint_candidates(
        secret, previous_secret, kind, user_id, payload,
        key_id=key_id, previous_key_id=previous_key_id,
        now=now)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        claimed = _claim_create_token(
            conn, user_id, token, candidates, kind)
        if claimed is not None:
            return claimed
        dataset_id = _insert_dataset(
            conn, user_id, name, contract, user_id,
            "contract_created",
        )
        _record_create_token(
            conn, user_id, token, dataset_id, fingerprint, kind)
        return dataset_id, "created"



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


def set_pattern_blocked(db_path, dataset_id, blocked, contract_version_id=None):
    """Flag a dataset whose pattern tripped the ReDoS guard.

    The scheduler never re-runs a blocked dataset. Clearing the flag with
    contract_version_id given only succeeds while that version is still
    the dataset's current contract, so a run against a stale snapshot
    cannot unblock an edited dataset. Transitions are audit-logged.
    Returns True when the flag changed.
    """
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE datasets SET pattern_blocked = ?"
            " WHERE id = ? AND pattern_blocked != ?"
            " AND (? IS NULL OR current_contract_version_id = ?)",
            (
                1 if blocked else 0,
                dataset_id,
                1 if blocked else 0,
                contract_version_id,
                contract_version_id,
            ),
        )
        if cur.rowcount == 0:
            return False
        row = conn.execute(
            "SELECT workspace_id FROM datasets WHERE id = ?", (dataset_id,)
        ).fetchone()
        event = "dataset_blocked" if blocked else "dataset_unblocked"
        summary = (
            "Dataset blocked by the pattern guard"
            if blocked
            else "Dataset unblocked after a passing check"
        )
        _audit(conn, event, summary, None, row["workspace_id"], dataset_id)
        return True


def is_pattern_blocked(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT pattern_blocked FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        return bool(row and row["pattern_blocked"])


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

    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute(
            "SELECT user_id, current_contract_version_id, contract_json"
            " FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if owner is not None:
            _check_run_quota(conn, owner["user_id"])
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
                _utc_now(),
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


def set_last_csv(db_path, dataset_id, text, filename):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE datasets SET last_csv_text = ?, last_filename = ? WHERE id = ?",
            (text, engine.shorten(filename, engine.MAX_FILENAME), dataset_id),
        )


def get_last_csv(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_csv_text, last_filename FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if not row or row["last_csv_text"] is None:
            return None
        return {"text": row["last_csv_text"], "filename": row["last_filename"]}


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
