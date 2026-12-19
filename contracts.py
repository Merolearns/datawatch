"""Contract versions and allowed-value suggestions (track FH).

Extracted verbatim from store.py: contract updates with version
history, warning allowed-value suggestions, and contract version
listing. Dataset clone and deletion live in contract_clone
(track JU) and are re-exported here. Warning allowed-value
suggestions and one-click adds live in contract_allowed
(track MA) and are re-exported here. store re-exports every name
here so existing callers are unchanged. contracts is canonical
for patching the functions defined here; contract_clone is
canonical for clone and deletion; contract_allowed is canonical
for the suggestion and add functions.
"""

import json

import audit as _audit_module
import dbconn
import engine
import events
import timeutil
from account_export import _delete_dataset_rows  # noqa: F401  (re-exported)
from acks import _is_sample_contract, _owned_dataset
from contract_clone import (  # noqa: F401  (re-exported)
    _clone_payload,
    clone_dataset,
    clone_dataset_once,
    delete_dataset,
)
from contract_allowed import (  # noqa: F401  (re-exported)
    add_allowed_value,
    warning_allowed_suggestions,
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
