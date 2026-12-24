"""Dataset and run CRUD (track GC).

Extracted verbatim from datasets.py: dataset create, run
save, and last-file storage. Pattern blocking lives in
dataset_pattern.py (track LK). Dataset reads live
in dataset_read.py (track JO) and run reads in run_read.py;
both are re-exported here.
datasets re-exports every name here so existing callers are
unchanged. Quota constants and checks stay in datasets, which
wires its quota helpers into this module at import time, so
patching datasets.MAX_* keeps biting exactly as before.
dataset_crud is canonical for patching _utc_now.
Run save lives in run_save.py (track OQ); save_run here is
a thin wrapper that passes this module's current
_check_run_quota and _utc_now globals into the leaf at
call time.
"""

import json

import run_save as _run_save_module

import audit as _audit_module
import dbconn
import engine
import events
import timeutil
from acks import _is_sample_contract
from dataset_pattern import (  # noqa: F401  (re-exported)
    is_pattern_blocked,
    set_pattern_blocked,
)
from dataset_read import (  # noqa: F401  (re-exported)
    dataset_health,
    get_dataset,
    list_datasets,
)
from run_read import get_run, latest_runs, list_runs  # noqa: F401  (re-exported)
from secret_tokens import (
    _claim_create_token,
    _create_fingerprint_candidates,
    _record_create_token,
)

_audit = _audit_module._audit
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


def _unwired_quota_helper(*args, **kwargs):
    raise RuntimeError(
        "dataset_crud quota helpers are wired by datasets at "
        "import time; import datasets first"
    )


# Wired by datasets at import time (quota helpers stay there with
# the quota constants they read).
_check_dataset_quota = _unwired_quota_helper
_check_run_quota = _unwired_quota_helper
_personal_workspace_id = _unwired_quota_helper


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
    return _run_save_module.save_run(
        db_path,
        dataset_id,
        filename,
        result,
        profile=profile,
        source=source,
        contract_version_id=contract_version_id,
        source_csv_text=source_csv_text,
        on_save=on_save,
        content_hash=content_hash,
        duplicate_of_run_id=duplicate_of_run_id,
        check_run_quota=_check_run_quota,
        utc_now=_utc_now,
        connect=_connect,
    )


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
