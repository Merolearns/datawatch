"""Warning acknowledgement queues (track IR).

Extracted verbatim from ack_review.py: the review queue,
near-ceiling list, upcoming expiries, and latest warning
groups. ack_review re-exports every name here so existing
callers are unchanged; patch them in this module, the
canonical home. Leaf module: imports ack_core, ack_matcher,
timeutil, and the standard library only.
"""

import json
from datetime import timedelta

import timeutil

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_is_sample_contract_json = _ack_core_module._is_sample_contract_json
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_review_paused = _ack_core_module.ack_review_paused

import ack_matcher as _ack_matcher_module
_ack_status = _ack_matcher_module._ack_status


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
        # ack_is_legacy and ack_review_paused read via .get,
        # which sqlite3.Row does not provide.
        row = dict(row)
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
