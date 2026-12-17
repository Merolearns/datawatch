"""Contract versions, clone, and dataset deletion (track FH).

Extracted verbatim from store.py: contract updates with version
history, warning allowed-value suggestions, contract version
listing, dataset clone (including the idempotent create-token
path), and dataset deletion. store re-exports every name here so
existing callers are unchanged. contracts is canonical for
patching these functions.
"""

import json

import audit as _audit_module
import dbconn
import engine
import events
import timeutil
from account_export import _delete_dataset_rows
from acks import _is_sample_contract, _owned_dataset
from datasets import _insert_dataset
from secret_tokens import (
    _claim_create_token,
    _create_fingerprint_candidates,
    _record_create_token,
)

_audit = _audit_module._audit
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


def _column_diff(old_columns, new_columns):
    old = {c["name"]: c for c in old_columns}
    new = {c["name"]: c for c in new_columns}
    return {
        "columns_added": len(new.keys() - old.keys()),
        "columns_removed": len(old.keys() - new.keys()),
        "columns_changed": sum(1 for k in old.keys() & new.keys() if old[k] != new[k]),
    }


def update_dataset_contract(
    db_path, dataset_id, user_id, name, contract, change_summary=None,
    return_changed=False,
):
    """Save an edited contract as a new immutable version and make it current.

    Old version rows are never updated. Editing alone leaves pattern_blocked
    as it is: only a passing run against the new version clears it.
    Returns the new version number, or None when the user does not own it.
    With return_changed, returns (version_number, changed) instead.

    A save whose contract checks exactly what the current version
    checks creates no version: acknowledgements are bound to the
    version, and a no-op edit must not reactivate them. Cosmetic
    differences (allowed-list order, explicit-versus-omitted
    defaults) are no-ops too. A rename alone updates the dataset
    name without a version for the same reason.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None
        engine.validate_contract(contract, name=name)
        old_contract = json.loads(row["contract_json"])
        if engine.contracts_semantically_equal(contract, old_contract):
            if name != row["name"]:
                conn.execute(
                    "UPDATE datasets SET name = ? WHERE id = ?",
                    (name, dataset_id),
                )
            current_no = conn.execute(
                "SELECT MAX(version_no) FROM contract_versions"
                " WHERE dataset_id = ?",
                (dataset_id,),
            ).fetchone()[0] or 0
            _audit(
                conn,
                "contract_save_unchanged",
                "Contract save made no effective change",
                user_id,
                row["workspace_id"],
                dataset_id,
                version_no=current_no,
                name_changed=name != row["name"],
            )
            return (current_no, False) if return_changed else current_no
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
            " created_by_user_id, change_summary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                (change_summary or "").strip()[:200] or None,
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET name = ?, contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (name, contract_json, version_id, dataset_id),
        )
        old_columns = old_contract.get("columns", [])
        converted_from_sample = _is_sample_contract(
            old_contract
        ) and not _is_sample_contract(contract)
        audit_metadata = _column_diff(old_columns, contract.get("columns", []))
        if converted_from_sample:
            audit_metadata["converted_from_sample"] = True
        _audit(
            conn,
            "contract_edited",
            f"Contract version {new_no} created",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            name_changed=name != row["name"],
            **audit_metadata,
        )
        if converted_from_sample:
            # Editing the sample into a real contract is the activation
            # point that sample creation deliberately did not count.
            with events.isolated(conn):
                events.contract_saved(conn, user_id, dataset_id)
        return (new_no, True) if return_changed else new_no


def warning_allowed_suggestions(db_path, dataset_id, contract, limit=20):
    """New allowed-list values seen as warnings on the latest run.

    Returns [{column, value, count}] for values that broke a
    warning-severity allowed list and are not in the current contract,
    so the owner can accept a legitimate new value in one click.
    Only the latest run counts; older runs may predate the contract.
    """
    columns = {
        column.get("name"): column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict)
    }
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id FROM runs WHERE dataset_id = ?"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return []
        rows = conn.execute(
            """
            SELECT column_name AS column, value, COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND rule = 'allowed'
              AND severity = 'warning' AND value IS NOT NULL
            GROUP BY column_name, value
            ORDER BY count DESC, column_name, value
            LIMIT ?
            """,
            (latest["id"], limit * 2),
        ).fetchall()
    suggestions = []
    for row in rows:
        column = columns.get(row["column"])
        if column is None or engine.column_rule_severity(
            column, "allowed"
        ) != "warning":
            continue
        if row["value"] in (column.get("allowed") or []):
            continue
        suggestions.append(
            {
                "column": row["column"],
                "value": row["value"],
                "count": row["count"],
                "run_id": latest["id"],
            }
        )
        if len(suggestions) >= limit:
            break
    return suggestions


def add_allowed_value(
    db_path, dataset_id, user_id, column_name, value, run_id=None
):
    """Add one value to an allowed list whose rule is warning severity.

    Saves a new immutable contract version and an audit entry, like a
    contract edit. Returns (new_version_no, None) on success or
    (None, plain_error). Guards: owner only, the column exists, its
    severity is warning, it has an allowed list, the value is new and
    within the contract limits (validate_contract re-checks all caps).
    The audit metadata carries counts and version numbers only, never
    the value itself.
    """
    if not isinstance(value, str) or not value or len(value) > engine.MAX_ALLOWED_VALUE:
        return None, "That value cannot be added to the allowed list."
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        contract = json.loads(row["contract_json"])
        target = None
        for column in contract.get("columns", []):
            if isinstance(column, dict) and column.get("name") == column_name:
                target = column
                break
        if target is None:
            return None, "That column is not in the current contract."
        if engine.column_rule_severity(target, "allowed") != "warning":
            return None, (
                "One-click add is only for warning-severity "
                "allowed-values rules. Edit the contract to change "
                "an error rule."
            )
        allowed = target.get("allowed")
        if not allowed:
            return None, "That column has no allowed-values list."
        if value in allowed:
            return None, "That value is already allowed."
        if run_id is not None:
            latest = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT 1",
                (dataset_id,),
            ).fetchone()
            if latest is None or latest["id"] != run_id:
                return None, (
                    "A newer run has arrived since this suggestion. "
                    "Review the latest run before adding values."
                )
        if not engine.value_satisfies_column(target, value):
            return None, (
                "That value breaks another rule on this column "
                "(type, range, or pattern), so it cannot be allowed "
                "without editing the contract."
            )
        target["allowed"] = [*allowed, value]
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError as exc:
            return None, str(exc)
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
            " created_by_user_id, change_summary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                "Allowed value added from a warning",
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (contract_json, version_id, dataset_id),
        )
        _audit(
            conn,
            "allowed_value_added",
            f"Allowed value added; contract version {new_no} created",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            allowed_count=len(target["allowed"]),
        )
        return new_no, None


def list_contract_versions(db_path, dataset_id, user_id, limit=None):
    """Newest first, or None when the user does not own the dataset."""
    with _connect(db_path) as conn:
        if _owned_dataset(conn, dataset_id, user_id) is None:
            return None
        rows = conn.execute(
            "SELECT id, dataset_id, version_no, contract_json, created_by_user_id,"
            " change_summary, created_at FROM contract_versions"
            " WHERE dataset_id = ? ORDER BY version_no DESC LIMIT ?",
            (dataset_id, -1 if limit is None else limit),
        ).fetchall()
    versions = []
    for row in rows:
        version = dict(row)
        version["contract"] = json.loads(version.pop("contract_json"))
        versions.append(version)
    return versions


def get_contract_version(db_path, version_id, user_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT v.id, v.dataset_id, v.version_no, v.contract_json,"
            " v.created_by_user_id, v.change_summary, v.created_at"
            " FROM contract_versions v JOIN datasets d ON d.id = v.dataset_id"
            " WHERE v.id = ? AND d.user_id = ?",
            (version_id, user_id),
        ).fetchone()
    if row is None:
        return None
    version = dict(row)
    version["contract"] = json.loads(version.pop("contract_json"))
    return version


def _clone_payload(conn, dataset_id, user_id, new_name):
    """(name, contract, pattern_blocked) a clone would create,
    or None when the user does not own the source."""
    row = _owned_dataset(conn, dataset_id, user_id)
    if row is None:
        return None
    name = (new_name or "").strip() or f"Copy of {row['name']}"[:engine.MAX_NAME]
    contract = json.loads(row["contract_json"])
    contract.pop("sample", None)
    contract["name"] = name
    return name, contract, row["pattern_blocked"]


def clone_dataset(db_path, dataset_id, user_id, new_name=None):
    """Copy the current contract and pattern block into a new dataset.
    Returns the new id, or None when the user does not own the source."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        payload = _clone_payload(conn, dataset_id, user_id, new_name)
        if payload is None:
            return None
        name, contract, pattern_blocked = payload
        return _insert_dataset(
            conn,
            user_id,
            name,
            contract,
            user_id,
            "contract_cloned",
            change_summary=f"Cloned from dataset {dataset_id}",
            pattern_blocked=pattern_blocked,
            source_dataset_id=dataset_id,
        )


def clone_dataset_once(db_path, dataset_id, user_id, new_name, token,
                       secret=None, previous_secret="",
                       key_id=None, previous_key_id=None,
                       now=None):
    """Clone at most once per form token, with the same
    created/replay/mismatch/gone semantics as
    create_dataset_once. Returns (new_id, state), or
    (None, "missing") when the user does not own the source
    and the token never claimed a clone. The fingerprint
    covers the source, the resulting name, and the contract
    as it stands at submit time, so an edited retry (a
    different name, or a source edited since the first clone)
    is a mismatch, never a silent second copy. A claimed
    token replays even if the source was deleted since; a
    deleted clone is gone and never auto-recreated.
    """
    if not token:
        new_id = clone_dataset(db_path, dataset_id, user_id, new_name)
        return new_id, "created" if new_id is not None else "missing"
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        payload = _clone_payload(conn, dataset_id, user_id, new_name)
        if payload is None:
            # Source gone or not owned: a claimed token still
            # answers replay/mismatch/gone for its clone. The
            # fingerprint cannot be recomputed without the
            # source, so an alive clone replays as-is.
            claimed = _claim_create_token(
                conn, user_id, token, None, "clone",
                source_id=dataset_id,
                result_name=(new_name or "").strip() or None)
            if claimed is not None:
                return claimed
            return None, "missing"
        name, contract, pattern_blocked = payload
        clone_payload = {
            "kind": "clone", "source": dataset_id,
            "name": name, "contract": contract,
        }
        fingerprint, candidates = \
            _create_fingerprint_candidates(
                secret, previous_secret, "clone", user_id,
                clone_payload, key_id=key_id,
                previous_key_id=previous_key_id, now=now)
        claimed = _claim_create_token(
            conn, user_id, token, candidates, "clone",
            source_id=dataset_id, result_name=name)
        if claimed is not None:
            return claimed
        new_id = _insert_dataset(
            conn,
            user_id,
            name,
            contract,
            user_id,
            "contract_cloned",
            change_summary=f"Cloned from dataset {dataset_id}",
            pattern_blocked=pattern_blocked,
            source_dataset_id=dataset_id,
        )
        _record_create_token(
            conn, user_id, token, new_id, fingerprint, "clone",
            source_id=dataset_id, result_name=name)
        return new_id, "created"


def delete_dataset(db_path, dataset_id, user_id) -> bool:
    """Owner only: remove the dataset and everything hanging off it in one
    transaction. Returns False (and deletes nothing) for anyone else."""
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False
        run_count = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()[0]
        _delete_dataset_rows(conn, dataset_id)
        _audit(
            conn,
            "dataset_deleted",
            "Dataset deleted",
            user_id,
            row["workspace_id"],
            dataset_id,
            runs_deleted=run_count,
        )
        return True
