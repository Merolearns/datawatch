"""Quotas, schedules, alert rules, and alerts.

Dataset and run CRUD moved to dataset_crud.py (track GC) and is
re-exported here so existing callers are unchanged. datasets is
canonical for patching the quota constants; dataset_crud is
canonical for patching _utc_now in the CRUD slice. Schedules,
alert rules, and alerts live in schedules_alerts.py (track FY)
and are re-exported here. Delivery history and digest rows live
in dataset_digest.py (track LD) and are re-exported here.
"""

import audit as _audit_module
import dbconn
import timeutil
from schedules_alerts import (  # noqa: F401  (re-exported)
    _add_minutes,
    acknowledge_alert,
    create_alert,
    get_alert_rules,
    get_schedule,
    list_alerts,
    list_due_schedules,
    set_alert_rules,
    touch_schedule,
    unread_alert_count,
    upsert_schedule,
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


# Track LD: delivery history and digest read queries live in
# dataset_digest.py; re-exported here so every existing caller
# is unchanged.
from dataset_digest import (  # noqa: F401  (re-exported)
    digest_rows,
    recent_deliveries,
)
