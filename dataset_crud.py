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
Last-file storage lives in dataset_last_csv.py (track SV)
and is re-exported here.
Dataset creation lives in dataset_create.py (track UT)
and is re-exported here; that leaf resolves its
collaborators through this module object at call time,
so the wired quota helpers and _utc_now below stay the
governing patch seams for the create bodies. The json,
engine, events, and secret-token imports below are kept
for that leaf to read through this module.
"""

import json  # noqa: F401  (read by dataset_create through this module)

import run_save as _run_save_module

import audit as _audit_module
import dbconn
import engine  # noqa: F401  (read by dataset_create through this module)
import events  # noqa: F401  (read by dataset_create through this module)
import timeutil
from acks import _is_sample_contract  # noqa: F401  (read by dataset_create)
from dataset_pattern import (  # noqa: F401  (re-exported)
    is_pattern_blocked,
    set_pattern_blocked,
)
from dataset_read import (  # noqa: F401  (re-exported)
    dataset_health,
    get_dataset,
    list_datasets,
)
from dataset_create import (  # noqa: F401  (re-exported)
    _insert_dataset,
    create_dataset,
    create_dataset_once,
)
from dataset_last_csv import get_last_csv, set_last_csv  # noqa: F401  (re-exported)
from run_read import get_run, latest_runs, list_runs  # noqa: F401  (re-exported)
from secret_tokens import (  # noqa: F401  (read by dataset_create through this module)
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
