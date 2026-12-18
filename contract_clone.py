"""Dataset clone and deletion (track JU).

Extracted verbatim from contracts.py: dataset clone (including
the idempotent create-token path) and dataset deletion.
contracts re-exports every name here so existing callers are
unchanged. contract_clone is canonical for patching these
functions; rebinding a name on contracts does not affect calls
resolved inside this module.
"""

import json

import audit as _audit_module
import dbconn
import engine
from account_export import _delete_dataset_rows
from acks import _owned_dataset
from datasets import _insert_dataset
from secret_tokens import (
    _claim_create_token,
    _create_fingerprint_candidates,
    _record_create_token,
)

_audit = _audit_module._audit
_connect = dbconn.connect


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
