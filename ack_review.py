"""Warning acknowledgement review, archive, and queues (track GP).

Extracted verbatim from ack_lifecycle.py: the snapshot history
writer, review deadlines and snoozes, dataset archive, and the
review/near-ceiling/expiry queues. ack_lifecycle re-exports every
name here so existing callers are unchanged; patch them in this
module, the canonical home. Leaf module: imports ack_core,
ack_matcher, audit, timeutil, and the standard library only.
"""

import json
from datetime import datetime, timedelta

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
ACK_SNAPSHOT_HISTORY_KEEP = (
    _ack_core_module.ACK_SNAPSHOT_HISTORY_KEEP
)
_connect = _ack_core_module._connect
_is_sample_contract_json = _ack_core_module._is_sample_contract_json
_owned_dataset = _ack_core_module._owned_dataset
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_utc_now = _ack_core_module._utc_now
ack_cadence_windows = _ack_core_module.ack_cadence_windows
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_review_paused = _ack_core_module.ack_review_paused
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active
_ack_status = _ack_matcher_module._ack_status


def _record_snapshot_history(
    conn, ack_id, kind, event, basis, operative_date, now_iso
):
    """Append one cadence snapshot history row. Basis may be a
    dict, JSON text, or None (a clear with no snapshot left).
    Counts and dates only: the basis snapshot itself carries
    no acknowledged values or group names, and nothing else
    is stored here."""
    parsed = _parse_cadence_basis(basis)
    # Strict allowlist: future basis fields must not leak
    # into retained history or exports without review.
    basis_dict = (
        {
            key: parsed[key]
            for key in (
                "basis", "interval_days", "window_days",
                "capped", "floored", "set_at",
            )
            if key in parsed
        }
        if parsed else None
    )
    conn.execute(
        "INSERT INTO ack_snapshot_history"
        " (acknowledgement_id, kind, event, basis_json,"
        "  window_days, operative_date, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ack_id,
            kind,
            event,
            json.dumps(basis_dict) if basis_dict else None,
            basis_dict.get("window_days") if basis_dict else None,
            operative_date,
            now_iso,
        ),
    )
    # Bounded retention: newest rows per acknowledgement, so
    # acknowledgement churn cannot grow history without
    # limit. The dataset page states when older rows were
    # pruned via the total it cannot show.
    conn.execute(
        "DELETE FROM ack_snapshot_history"
        " WHERE acknowledgement_id = ? AND id NOT IN"
        " (SELECT id FROM ack_snapshot_history"
        "  WHERE acknowledgement_id = ?"
        "  ORDER BY id DESC LIMIT ?)",
        (ack_id, ack_id, ACK_SNAPSHOT_HISTORY_KEEP),
    )


def set_ack_review_deadline(
    db_path, ack_id, deadline_iso, basis=None
):
    """Stamp a forced-review deadline once, with the cadence
    basis snapshot behind it. Returns True when this call
    set it."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ?, review_basis = ?"
            " WHERE id = ? AND review_deadline_at IS NULL"
            " AND revoked_at IS NULL AND consumed_at IS NULL",
            (
                deadline_iso,
                json.dumps(basis) if basis else None,
                ack_id,
            ),
        )
        if cur.rowcount > 0:
            _record_snapshot_history(
                conn, ack_id, "review",
                "review_deadline_set", basis, deadline_iso,
                _utc_now(),
            )
        return cur.rowcount > 0


def mark_ack_review_alerted(db_path, ack, kind, now=None):
    """Record one forced-review alert (warned or paused)
    exactly once. Returns True when this call marked it.
    The pause is audited; the warning is an alert only."""
    column = {
        "review_warned": "review_warned_at",
        "review_paused": "review_paused_alerted_at",
    }[kind]
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE warning_acknowledgements SET {column} = ?"
            f" WHERE id = ? AND {column} IS NULL",
            (now_iso, ack["id"]),
        )
        if cur.rowcount == 0:
            return False
        if kind == "review_paused":
            _audit(
                conn,
                "warning_acknowledgement_review_paused",
                "Legacy warning acknowledgement paused at "
                "its review deadline",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def snooze_ack_review_deadline(
    db_path, ack_id, dataset_id, user_id, reason, now=None
):
    """Snooze one forced-review deadline once, for one cadence
    window, with the owner's reason recorded on the
    acknowledgement (never in alerts or audit metadata).
    Extends from the later of now and the current deadline, so
    snoozing a paused acknowledgement resumes it. Returns
    (True, new_deadline_iso) or (False, plain_error)."""
    reason = (reason or "").strip()
    if not reason:
        return False, (
            "Enter a short reason for snoozing this review "
            "deadline."
        )
    if len(reason) > 200:
        return False, (
            "Keep the snooze reason to 200 characters or fewer."
        )
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, (
                "That acknowledgement is no longer active."
            )
        if not ack["review_deadline_at"] or not ack_is_legacy(
            dict(ack)
        ):
            return False, (
                "That acknowledgement has no review deadline "
                "to snooze."
            )
        if ack["review_snoozed_at"]:
            return False, (
                "This review deadline was already snoozed "
                "once. Set explicit limits, deliver a real "
                "file, or archive the dataset instead."
            )
        windows = ack_cadence_windows(db_path, dataset_id)
        window_days = windows["review_days"]
        review_basis = json.dumps(
            cadence_basis_snapshot(
                windows, "review", now=now_dt
            )
        )
        base = max(now_iso, ack["review_deadline_at"])
        new_deadline = (
            datetime.fromisoformat(base)
            + timedelta(days=window_days)
        ).isoformat()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = ?,"
            " review_basis = ?,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL,"
            " review_snoozed_at = ?,"
            " review_snooze_reason = ?"
            " WHERE id = ? AND review_snoozed_at IS NULL"
            " AND review_deadline_at IS NOT NULL",
            (
                new_deadline, review_basis, now_iso, reason,
                ack_id,
            ),
        )
        if cur.rowcount == 0:
            return False, (
                "This review deadline was already snoozed "
                "once."
            )
        _record_snapshot_history(
            conn, ack_id, "review", "review_snoozed",
            review_basis, new_deadline, now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_review_snoozed",
            "Legacy warning acknowledgement review deadline "
            "snoozed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            snooze_window_days=window_days,
        )
        return True, new_deadline


def clear_ack_review_deadline(db_path, ack, now=None):
    """Clear a forced-review deadline because the dataset
    stopped being scheduled-only (schedule disabled or a
    source URL set), so a real delivery can record limits
    again. Audited; returns True when this call cleared it.
    The snooze marker is kept, so toggling configuration
    cannot mint a fresh snooze. A paused acknowledgement is
    never cleared this way: the pause persists until
    explicit limits, a real delivery, or a snooze."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute(
            "SELECT review_deadline_at, review_basis"
            " FROM warning_acknowledgements WHERE id = ?",
            (ack["id"],),
        ).fetchone()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = NULL,"
            " review_basis = NULL,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL"
            " WHERE id = ? AND review_deadline_at IS NOT NULL"
            " AND review_deadline_at > ?",
            (ack["id"], _utc_now()),
        )
        if cur.rowcount == 0:
            return False
        _record_snapshot_history(
            conn, ack["id"], "review",
            "review_deadline_cleared",
            before["review_basis"] if before else None,
            before["review_deadline_at"] if before else None,
            _utc_now(),
        )
        _audit(
            conn,
            "warning_acknowledgement_review_deadline_cleared",
            "Legacy warning acknowledgement review deadline "
            "cleared",
            ack["user_id"],
            ack["workspace_id"],
            ack["dataset_id"],
            acknowledgement_id=ack["id"],
        )
        return True


def set_dataset_archived(
    db_path, dataset_id, user_id, archived, now=None
):
    """Archive or unarchive a dataset. Archiving keeps all
    data and stops scheduling, freshness and acknowledgement
    lifecycle alerts. Review deadlines and provisional
    windows freeze: unarchiving shifts them by the archived
    duration, so remaining time is preserved and archive
    cycles cannot mint fresh windows or snoozes. Owner only,
    audited. Returns (True, None) or (False, plain_error)."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        if archived and row["archived_at"]:
            return False, "That dataset is already archived."
        if not archived and not row["archived_at"]:
            return False, "That dataset is not archived."
        conn.execute(
            "UPDATE datasets SET archived_at = ? WHERE id = ?",
            (now_iso if archived else None, dataset_id),
        )
        if not archived and row["archived_at"]:
            frozen = (
                datetime.fromisoformat(now_iso)
                - datetime.fromisoformat(row["archived_at"])
            )
            if frozen.total_seconds() > 0:
                for column in (
                    "review_deadline_at",
                    "backfill_provisional_until",
                ):
                    rows = conn.execute(
                        f"SELECT id, {column} AS stamp"
                        " FROM warning_acknowledgements"
                        f" WHERE dataset_id = ?"
                        f" AND {column} IS NOT NULL",
                        (dataset_id,),
                    ).fetchall()
                    for ack_row in rows:
                        shifted = (
                            datetime.fromisoformat(
                                ack_row["stamp"]
                            )
                            + frozen
                        ).isoformat()
                        conn.execute(
                            "UPDATE warning_acknowledgements"
                            f" SET {column} = ? WHERE id = ?",
                            (shifted, ack_row["id"]),
                        )
        _audit(
            conn,
            "dataset_archived" if archived
            else "dataset_unarchived",
            "Dataset archived" if archived
            else "Dataset unarchived",
            user_id,
            row["workspace_id"],
            dataset_id,
        )
        return True, None


def ack_review_queue(db_path, user_id, now=None):
    """Acknowledgements awaiting an owner decision, per
    dataset, for the digest review queue: provisional
    recorded limits awaiting confirm, adjust, or rollback,
    and legacy acknowledgements with a forced-review
    deadline (paused ones counted apart). Returns
    {dataset_id: {provisional, review_deadline,
    review_paused, earliest_deadline}}."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " AND (a.backfill_provisional_until IS NOT NULL"
            "      OR a.review_deadline_at IS NOT NULL)"
            " AND d.archived_at IS NULL"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        if _is_sample_contract_json(row["contract_json"]):
            continue
        entry = result.setdefault(row["dataset_id"], {
            "provisional": 0,
            "review_deadline": 0,
            "review_paused": 0,
            "earliest_deadline": None,
        })
        deadlines = []
        if row["backfill_provisional_until"]:
            entry["provisional"] += 1
            deadlines.append(row["backfill_provisional_until"])
        if row["review_deadline_at"] and ack_is_legacy(row):
            if ack_review_paused(row, now_iso):
                entry["review_paused"] += 1
            else:
                entry["review_deadline"] += 1
            deadlines.append(row["review_deadline_at"])
        for deadline in deadlines:
            if (
                entry["earliest_deadline"] is None
                or deadline < entry["earliest_deadline"]
            ):
                entry["earliest_deadline"] = deadline
    return {
        dataset_id: entry
        for dataset_id, entry in result.items()
        if entry["provisional"]
        or entry["review_deadline"]
        or entry["review_paused"]
    }


def near_ceiling_acknowledgements(db_path, user_id, now=None):
    """Active acknowledgements whose latest matched volume is
    within the near-ceiling share of their ceiling, per dataset,
    for the digest. Returns {dataset_id: [entry, ...]} with the
    numbers shown; sample datasets are excluded by the caller."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.* FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.ceiling IS NOT NULL"
            " AND a.last_matched_count IS NOT NULL"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        entry = dict(row)
        if ack_near_ceiling(entry):
            result.setdefault(entry["dataset_id"], []).append(entry)
    return result


def upcoming_ack_expiries(db_path, user_id, now=None, days=7):
    """Active acknowledgements expiring within the next days,
    per dataset, for the digest. Returns {dataset_id: count}."""
    now_dt = now or timeutil.utc_now()
    horizon = (now_dt + timedelta(days=days)).isoformat()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.dataset_id, COUNT(*) AS n"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.expires_at IS NOT NULL"
            " AND a.expires_at > ? AND a.expires_at <= ?"
            " GROUP BY a.dataset_id",
            (user_id, now_iso, horizon),
        ).fetchall()
    return {row["dataset_id"]: row["n"] for row in rows}


def latest_warning_groups(db_path, dataset_id, limit=50):
    """Warning groups on the latest run, for acknowledge forms.

    Grouped by column, rule, exact value, group identity, and
    acknowledged mark from the retained violation list. When the
    run's list was truncated
    the groups may be partial; the run row says so and the page
    discloses it. Returns (run_id, groups, truncated)."""
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id, violation_metadata_json FROM runs"
            " WHERE dataset_id = ? ORDER BY created_at DESC, id DESC"
            " LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return None, [], False
        rows = conn.execute(
            """
            SELECT column_name AS column, rule, value, acknowledged,
                   group_value, group_by, rule_fingerprint,
                   COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND severity = 'warning'
            GROUP BY column_name, rule, value, acknowledged,
                     group_value, group_by, rule_fingerprint
            ORDER BY acknowledged, count DESC, column_name, rule, value
            LIMIT ?
            """,
            (latest["id"], limit),
        ).fetchall()
    truncated = False
    if latest["violation_metadata_json"]:
        truncated = bool(
            json.loads(latest["violation_metadata_json"]).get(
                "violations_truncated"
            )
        )
    groups = []
    for row in rows:
        group = dict(row)
        group["acknowledged"] = bool(group["acknowledged"])
        group["run_id"] = latest["id"]
        groups.append(group)
    # The violation flag is a run-time snapshot: a warning
    # acknowledged after that run still offered an Acknowledge
    # button, and resubmitting only earned an overlap error.
    # Mark groups an active acknowledgement already covers.
    now_iso = timeutil.utc_now().isoformat()
    with _connect(db_path) as conn:
        dataset = conn.execute(
            "SELECT current_contract_version_id FROM datasets"
            " WHERE id = ?", (dataset_id,)).fetchone()
        acks = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ?", (dataset_id,)).fetchall()
    version = (dataset["current_contract_version_id"]
               if dataset else None)
    active = [ack for ack in acks
              if _ack_status(ack, version, now_iso) == "active"]
    for group in groups:
        if group["acknowledged"]:
            continue
        for ack in active:
            if (ack["column_name"] or "") != (group["column"] or ""):
                continue
            if ack["rule"] != group["rule"]:
                continue
            if ack["value"] is not None and \
                    ack["value"] != group["value"]:
                continue
            if ack["group_value"] is not None and \
                    ack["group_value"] != group["group_value"]:
                continue
            group["acknowledged"] = True
            break
    return latest["id"], groups, truncated
