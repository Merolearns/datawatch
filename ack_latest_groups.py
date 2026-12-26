"""Latest-run warning groups for acknowledge forms (track TJ).

Extracted verbatim from ack_queues.py: the warning groups on
the latest run, grouped for the acknowledge forms, with groups
an active acknowledgement already covers marked from the
run-time snapshot. ack_queues re-exports the name here so
existing callers are unchanged; patch it in this module, the
canonical home. Patching the ack_queues attribute replaces
only that facade binding and does not rebind this leaf or the
facades above it. The function pickles under this module path;
old-path pickles resolve through the ack_queues re-export.
Leaf module: imports ack_core, ack_matcher, timeutil, and the
standard library only.
"""

import json

import timeutil

import ack_core as _ack_core_module
_connect = _ack_core_module._connect

import ack_matcher as _ack_matcher_module
_ack_status = _ack_matcher_module._ack_status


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
