"""Expected group lists: populate and rename review (track EN).

Extracted verbatim from store.py; store re-exports every name here
so existing callers are unchanged. Leaf module: imports dbconn,
engine, timeutil, audit, acks, and the standard library only.
"""

import json
from datetime import datetime, timedelta

import acks as _acks_module
import audit as _audit_module
import dbconn
import engine
import timeutil

_audit = _audit_module._audit
_owned_dataset = _acks_module._owned_dataset


_connect = dbconn.connect


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


# --- Expected group lists: populate and rename review -------------------
#
# Named expected lists live in the contract JSON, so they version,
# clone, export, and reactivate acknowledgements with the contract.
# The helpers below read the latest run's retained source text:
# populate offers its distinct group values for the builder, and
# rename review pairs a missing expected group with a look-alike
# arrival for the owner to accept or ignore. Nothing auto-applies.
#
# Rename lifecycle state lives beside the contract, not in it: a
# dismissal is bound to the contract version it was made under, so
# any contract or list change (a new version) lets the suggestion
# return; an accept-both transition keeps the old and new names in
# the list for a chosen number of deliveries or days, either name
# satisfies presence while it runs, and the old name drops
# automatically at the end with an audit entry and an alert.

MAX_RENAME_TRANSITION_DELIVERIES = 100
MAX_RENAME_TRANSITION_DAYS = 365


def _init_group_rename_lifecycle(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS group_rename_dismissals (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            contract_version_id INTEGER,
            list_name TEXT NOT NULL DEFAULT '',
            rule_index INTEGER NOT NULL DEFAULT -1,
            group_by TEXT NOT NULL,
            expected TEXT NOT NULL,
            arrived TEXT NOT NULL,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (dataset_id, contract_version_id, list_name,
                    rule_index, expected, arrived)
        );
        CREATE TABLE IF NOT EXISTS group_rename_transitions (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            list_name TEXT NOT NULL DEFAULT '',
            rule_index INTEGER NOT NULL DEFAULT -1,
            group_by TEXT NOT NULL,
            old_value TEXT NOT NULL,
            new_value TEXT NOT NULL,
            remaining_deliveries INTEGER,
            expires_at TEXT,
            contract_version_id INTEGER,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            completed_at TEXT,
            completion_reason TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_rename_dismissals_dataset
            ON group_rename_dismissals (dataset_id, contract_version_id);
        CREATE INDEX IF NOT EXISTS idx_rename_transitions_dataset
            ON group_rename_transitions (dataset_id, completed_at);
        """
    )


def _latest_run_source(conn, dataset_id):
    """(run_id, source_text, created_at) of the latest run.

    (None, None, None) when there is no run or it kept no source.
    """
    row = conn.execute(
        "SELECT id, source_csv_text, created_at FROM runs"
        " WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()
    if row is None or row["source_csv_text"] is None:
        return None, None, None
    return row["id"], row["source_csv_text"], row["created_at"]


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


def _contract_headers(contract, rows):
    """Contract column name to arrived file header (alias resolved)."""
    arrived = set(rows[0]) if rows else set()
    headers = {}
    for column in (contract or {}).get("columns", []):
        if not isinstance(column, dict) or not column.get("name"):
            continue
        name = column["name"]
        if name in arrived:
            headers[name] = name
            continue
        headers[name] = next(
            (
                alias
                for alias in column.get("aliases") or []
                if alias in arrived
            ),
            None,
        )
    return headers


def latest_group_values(db_path, dataset_id, contract):
    """Distinct group values from the latest delivery, per group column.

    Returns {group_by: {"values": [...], "total": n, "run_id": id}}
    for each column a grouped rule groups by. Values are sorted,
    blank and type-invalid cells excluded, capped at the expected
    list cap with the true total disclosed so truncation never
    looks complete. Empty when the latest run kept no source text.
    The builder fills a list from this for owner review; nothing
    is saved until the owner submits the contract form.
    """
    group_columns = []
    for rule in (contract or {}).get("cross_rules") or []:
        if (
            isinstance(rule, dict)
            and rule.get("kind") in engine.GROUP_KINDS
            and rule.get("group_by")
            and rule["group_by"] not in group_columns
        ):
            group_columns.append(rule["group_by"])
    if not group_columns:
        return {}
    with _connect(db_path) as conn:
        run_id, text, created_at = _latest_run_source(conn, dataset_id)
    if text is None:
        return {}
    try:
        rows = engine.parse_csv_text(text)
    except ValueError:
        return {}
    headers = _contract_headers(contract, rows)
    columns = {
        column["name"]: column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    result = {}
    for group_by in group_columns:
        header = headers.get(group_by)
        column = columns.get(group_by)
        if header is None or column is None:
            continue
        values = {
            row.get(header, "")
            for row in rows
            if row.get(header, "")
            and engine.type_is_valid(
                row.get(header, ""),
                column.get("type", "string"),
                column.get("date_format"),
            )
        }
        ordered = sorted(values)
        result[group_by] = {
            "values": ordered[:engine.MAX_EXPECTED_GROUPS],
            "total": len(ordered),
            "run_id": run_id,
            "run_created_at": created_at,
        }
    return result


def group_rename_suggestions(
    db_path, dataset_id, contract, contract_version_id=None
):
    """Likely group renames on the latest run, for owner review.

    Returns [{list_name, rule_index, group_by, expected, arrived,
    run_id, run_created_at, rule_count, contract_version_id}].
    Only suggestions already proven acceptable (the renamed
    contract validates whole) are offered, so the button never
    dead-ends. Dismissed pairs stay hidden until the contract or
    list changes (a new contract version). Empty when the latest
    run kept no source text.
    """
    with _connect(db_path) as conn:
        run_id, text, created_at = _latest_run_source(conn, dataset_id)
        if contract_version_id is None:
            row = conn.execute(
                "SELECT current_contract_version_id FROM datasets"
                " WHERE id = ?",
                (dataset_id,),
            ).fetchone()
            contract_version_id = (
                row["current_contract_version_id"] if row else None
            )
        dismissed = {
            (
                row["list_name"],
                row["rule_index"],
                row["expected"],
                row["arrived"],
            )
            for row in conn.execute(
                "SELECT list_name, rule_index, expected, arrived"
                " FROM group_rename_dismissals"
                " WHERE dataset_id = ?"
                " AND contract_version_id IS ?",
                (dataset_id, contract_version_id),
            ).fetchall()
        }
    if text is None:
        return []
    try:
        rows = engine.parse_csv_text(text)
    except ValueError:
        return []
    headers = _contract_headers(contract, rows)
    rules = (contract or {}).get("cross_rules") or []
    suggestions = []
    for suggestion in engine.expected_group_renames(
        contract, rows, headers
    ):
        if (
            suggestion["list_name"] or "",
            -1 if suggestion["list_name"] else suggestion["rule_index"],
            suggestion["expected"],
            suggestion["arrived"],
        ) in dismissed:
            continue
        if suggestion["list_name"]:
            rule_count = sum(
                1
                for rule in rules
                if isinstance(rule, dict)
                and rule.get("expected_list")
                == suggestion["list_name"]
            )
        else:
            rule_count = 1
        # Prove acceptance would succeed before offering it: the
        # arrived value must fit every rule reading the list.
        mutated = json.loads(json.dumps(contract))
        if suggestion["list_name"]:
            values = mutated["expected_lists"][
                suggestion["list_name"]
            ]
            mutated["expected_lists"][suggestion["list_name"]] = [
                suggestion["arrived"]
                if value == suggestion["expected"]
                else value
                for value in values
            ]
        else:
            rule = mutated["cross_rules"][suggestion["rule_index"]]
            rule["expected_groups"] = [
                suggestion["arrived"]
                if value == suggestion["expected"]
                else value
                for value in rule.get("expected_groups") or []
            ]
        try:
            engine.validate_contract(mutated)
        except ValueError:
            continue
        suggestions.append(
            {
                **suggestion,
                "run_id": run_id,
                "run_created_at": created_at,
                "rule_count": rule_count,
                "contract_version_id": contract_version_id,
            }
        )
    return suggestions


def accept_group_rename(
    db_path, dataset_id, user_id, *, list_name, rule_index,
    expected, arrived, run_id=None, contract_version_id=None,
    transition_deliveries=None, transition_days=None,
):
    """Accept a suggested group rename as a new contract version.

    Replaces the expected value with the arrived one in the named
    list (or the rule's embedded list), so every rule reading that
    list follows. With transition_deliveries or transition_days,
    both names stay in the list for that span instead: either name
    satisfies presence while the transition runs, then the old
    name drops automatically (see record_group_rename_delivery
    and expire_group_rename_transitions). Guards: owner only, the
    rename must still be a current suggestion on the latest run
    (no arbitrary edits through this route, no stale page), the
    new value must fit the contract (allowed lists, filters, caps
    revalidated whole). Audit metadata carries counts and version
    numbers only, never the values. Returns (new_version_no,
    None) or (None, error).
    """
    if transition_deliveries is not None and transition_days is not None:
        return None, (
            "Pick one transition span: a number of deliveries or "
            "a number of days, not both."
        )
    if transition_deliveries is not None and not (
        isinstance(transition_deliveries, int)
        and not isinstance(transition_deliveries, bool)
        and 1 <= transition_deliveries
        <= MAX_RENAME_TRANSITION_DELIVERIES
    ):
        return None, (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DELIVERIES} deliveries."
        )
    if transition_days is not None and not (
        isinstance(transition_days, int)
        and not isinstance(transition_days, bool)
        and 1 <= transition_days <= MAX_RENAME_TRANSITION_DAYS
    ):
        return None, (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DAYS} days."
        )
    transition = (
        transition_deliveries is not None or transition_days is not None
    )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        if (
            contract_version_id is not None
            and row["current_contract_version_id"]
            != contract_version_id
        ):
            return None, (
                "The contract changed since this suggestion. "
                "Review the current suggestions."
            )
        latest_id, text, _created = _latest_run_source(conn, dataset_id)
        if text is None or (run_id is not None and run_id != latest_id):
            return None, (
                "A newer run has arrived since this suggestion. "
                "Review the latest run before accepting renames."
            )
        contract = json.loads(row["contract_json"])
        try:
            rows = engine.parse_csv_text(text)
        except ValueError:
            rows = []
        headers = _contract_headers(contract, rows)
        current = engine.expected_group_renames(contract, rows, headers)
        match = next(
            (
                suggestion
                for suggestion in current
                if suggestion["expected"] == expected
                and suggestion["arrived"] == arrived
                and (
                    suggestion["list_name"] == list_name
                    if list_name
                    else suggestion["list_name"] is None
                    and suggestion["rule_index"] == rule_index
                )
            ),
            None,
        )
        if match is None:
            return None, (
                "That rename is no longer suggested by the latest "
                "run. Review the current suggestions."
            )
        if list_name:
            values = (contract.get("expected_lists") or {}).get(
                list_name
            )
            if not isinstance(values, list) or expected not in values:
                return None, "That expected list has changed."
            if arrived in values:
                return None, "That group is already in the list."
            contract["expected_lists"][list_name] = (
                [*values, arrived]
                if transition
                else [
                    arrived if value == expected else value
                    for value in values
                ]
            )
            list_count = len(contract["expected_lists"][list_name])
        else:
            rules = contract.get("cross_rules") or []
            if not 0 <= rule_index < len(rules):
                return None, "That rule has changed."
            values = rules[rule_index].get("expected_groups") or []
            if expected not in values:
                return None, "That expected list has changed."
            if arrived in values:
                return None, "That group is already in the list."
            rules[rule_index]["expected_groups"] = (
                [*values, arrived]
                if transition
                else [
                    arrived if value == expected else value
                    for value in values
                ]
            )
            list_count = len(rules[rule_index]["expected_groups"])
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError as exc:
            return None, str(exc)
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no,"
            " contract_json, created_by_user_id, change_summary,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                (
                    "Expected group rename transition started"
                    if transition
                    else "Expected group rename accepted"
                ),
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (contract_json, version_id, dataset_id),
        )
        if transition:
            expires_at = (
                (
                    timeutil.utc_now()
                    + timedelta(days=transition_days)
                ).isoformat()
                if transition_days is not None
                else None
            )
            conn.execute(
                "INSERT INTO group_rename_transitions"
                " (dataset_id, list_name, rule_index, group_by,"
                " old_value, new_value, remaining_deliveries,"
                " expires_at, contract_version_id,"
                " created_by_user_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_id,
                    list_name or "",
                    -1 if list_name else rule_index,
                    match["group_by"],
                    expected,
                    arrived,
                    transition_deliveries,
                    expires_at,
                    version_id,
                    user_id,
                    _utc_now(),
                ),
            )
        _audit(
            conn,
            (
                "expected_group_rename_transition_started"
                if transition
                else "expected_group_renamed"
            ),
            (
                "Expected group rename transition started; "
                f"contract version {new_no} created"
                if transition
                else "Expected group rename accepted; contract "
                f"version {new_no} created"
            ),
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            list_count=list_count,
            named_list=bool(list_name),
            transition_deliveries=transition_deliveries,
            transition_days=transition_days,
        )
        return new_no, None


def dismiss_group_rename(
    db_path, dataset_id, user_id, *, list_name, rule_index,
    expected, arrived, run_id=None, contract_version_id=None,
):
    """Dismiss a suggested group rename for this contract version.

    The pair stays hidden until the contract or list changes (a
    new contract version), then the suggestion can return. Same
    guards as accepting: owner only, still a current suggestion
    on the latest run, no stale page. Audited with counts and
    booleans only, never the values. Returns (True, None) or
    (None, error); dismissing twice is a quiet success.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        if (
            contract_version_id is not None
            and row["current_contract_version_id"]
            != contract_version_id
        ):
            return None, (
                "The contract changed since this suggestion. "
                "Review the current suggestions."
            )
        latest_id, text, _created = _latest_run_source(conn, dataset_id)
        if text is None or (run_id is not None and run_id != latest_id):
            return None, (
                "A newer run has arrived since this suggestion. "
                "Review the latest run before dismissing renames."
            )
        contract = json.loads(row["contract_json"])
        try:
            rows = engine.parse_csv_text(text)
        except ValueError:
            rows = []
        headers = _contract_headers(contract, rows)
        match = next(
            (
                suggestion
                for suggestion in engine.expected_group_renames(
                    contract, rows, headers
                )
                if suggestion["expected"] == expected
                and suggestion["arrived"] == arrived
                and (
                    suggestion["list_name"] == list_name
                    if list_name
                    else suggestion["list_name"] is None
                    and suggestion["rule_index"] == rule_index
                )
            ),
            None,
        )
        if match is None:
            return None, (
                "That rename is no longer suggested by the latest "
                "run. Review the current suggestions."
            )
        cur = conn.execute(
            "INSERT OR IGNORE INTO group_rename_dismissals"
            " (dataset_id, contract_version_id, list_name,"
            " rule_index, group_by, expected, arrived,"
            " created_by_user_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                row["current_contract_version_id"],
                list_name or "",
                -1 if list_name else rule_index,
                match["group_by"],
                expected,
                arrived,
                user_id,
                _utc_now(),
            ),
        )
        if cur.rowcount:
            _audit(
                conn,
                "expected_group_rename_dismissed",
                "Expected group rename suggestion dismissed",
                user_id,
                row["workspace_id"],
                dataset_id,
                named_list=bool(list_name),
            )
        return True, None


def list_group_rename_transitions(db_path, dataset_id):
    """Active accept-both transitions for the dataset page."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, list_name, rule_index, group_by, old_value,"
            " new_value, remaining_deliveries, expires_at, created_at"
            " FROM group_rename_transitions"
            " WHERE dataset_id = ? AND completed_at IS NULL"
            " ORDER BY id",
            (dataset_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def active_group_aliases(db_path, dataset_id):
    """Presence aliases from active rename transitions.

    Each alias lets either the old or the new name satisfy the
    expected-group presence check for the rules reading that
    list, while both names stay listed (so strict mode flags
    neither). Engine.validate applies an alias only when both
    names are in the rule's expected list.
    """
    return [
        {
            "list_name": row["list_name"] or None,
            "rule_index": row["rule_index"],
            "group_by": row["group_by"],
            "old": row["old_value"],
            "new": row["new_value"],
        }
        for row in list_group_rename_transitions(db_path, dataset_id)
    ]


def _complete_group_rename_transition(conn, transition, reason):
    """Drop the old name at the end of a transition.

    Runs inside the caller's transaction. Returns a completion
    dict for alert dispatch, or None when the transition was
    already completed. When the list no longer holds both names
    the transition is superseded and nothing changes; when the
    drop would break the contract the transition ends blocked
    and the owner is alerted to edit the list by hand. Audit
    metadata carries counts and version numbers only.
    """
    row = conn.execute(
        "SELECT d.*, u.id AS owner_id FROM datasets d"
        " JOIN users u ON u.id = d.user_id WHERE d.id = ?",
        (transition["dataset_id"],),
    ).fetchone()
    if row is None:
        return None
    contract = json.loads(row["contract_json"])
    list_name = transition["list_name"] or None
    if list_name:
        values = (contract.get("expected_lists") or {}).get(list_name)
    else:
        rules = contract.get("cross_rules") or []
        index = transition["rule_index"]
        values = (
            rules[index].get("expected_groups")
            if 0 <= index < len(rules)
            and isinstance(rules[index], dict)
            else None
        )
    old = transition["old_value"]
    new = transition["new_value"]
    dropped = False
    blocked = False
    new_no = None
    if (
        isinstance(values, list)
        and old in values
        and new in values
    ):
        kept = [value for value in values if value != old]
        if list_name:
            contract["expected_lists"][list_name] = kept
        else:
            contract["cross_rules"][transition["rule_index"]][
                "expected_groups"
            ] = kept
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError:
            blocked = True
        else:
            prev_no = conn.execute(
                "SELECT MAX(version_no) FROM contract_versions"
                " WHERE dataset_id = ?",
                (transition["dataset_id"],),
            ).fetchone()[0] or 0
            new_no = prev_no + 1
            contract_json = json.dumps(contract)
            version_id = conn.execute(
                "INSERT INTO contract_versions (dataset_id,"
                " version_no, contract_json, created_by_user_id,"
                " change_summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    transition["dataset_id"],
                    new_no,
                    contract_json,
                    transition["created_by_user_id"],
                    "Expected group rename transition finished",
                    _utc_now(),
                ),
            ).lastrowid
            conn.execute(
                "UPDATE datasets SET contract_json = ?,"
                " current_contract_version_id = ? WHERE id = ?",
                (contract_json, version_id, transition["dataset_id"]),
            )
            dropped = True
    cur = conn.execute(
        "UPDATE group_rename_transitions SET completed_at = ?,"
        " completion_reason = ? WHERE id = ?"
        " AND completed_at IS NULL",
        (
            _utc_now(),
            "blocked" if blocked else reason,
            transition["id"],
        ),
    )
    if not cur.rowcount:
        return None
    _audit(
        conn,
        "expected_group_rename_transition_completed",
        "Expected group rename transition finished",
        transition["created_by_user_id"],
        row["workspace_id"],
        transition["dataset_id"],
        dropped=dropped,
        blocked=blocked,
        reason=reason,
        new_version_no=new_no,
        named_list=bool(list_name),
    )
    return {
        "id": transition["id"],
        "dataset_id": transition["dataset_id"],
        "dataset_name": row["name"],
        "dropped": dropped,
        "blocked": blocked,
        "reason": reason,
    }


def record_group_rename_delivery(db_path, dataset_id):
    """Count one delivery against delivery-based transitions.

    Called after a manual, API, or URL delivery is saved; the
    delivery that spends the last count still judged with both
    names, and the old name drops for the next one. Returns
    completion dicts for alert dispatch.
    """
    completed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM group_rename_transitions"
            " WHERE dataset_id = ? AND completed_at IS NULL"
            " AND remaining_deliveries IS NOT NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
        for transition in rows:
            remaining = transition["remaining_deliveries"] - 1
            conn.execute(
                "UPDATE group_rename_transitions"
                " SET remaining_deliveries = ? WHERE id = ?",
                (max(remaining, 0), transition["id"]),
            )
            if remaining <= 0:
                done = _complete_group_rename_transition(
                    conn, dict(transition), "deliveries"
                )
                if done:
                    completed.append(done)
    return completed


def expire_group_rename_transitions(db_path, now=None):
    """Finish day-based transitions whose span has ended.

    Scheduler tick entry point. Returns completion dicts for
    alert dispatch.
    """
    now_iso = (
        now.isoformat()
        if isinstance(now, datetime)
        else now or _utc_now()
    )
    completed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM group_rename_transitions"
            " WHERE completed_at IS NULL AND expires_at IS NOT NULL"
            " AND expires_at <= ? ORDER BY id",
            (now_iso,),
        ).fetchall()
        for transition in rows:
            done = _complete_group_rename_transition(
                conn, dict(transition), "days"
            )
            if done:
                completed.append(done)
    return completed
