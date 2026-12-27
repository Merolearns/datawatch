"""Dataset creation (track UT).

The create group of dataset_crud (_insert_dataset,
create_dataset, and create_dataset_once) moved here
verbatim. Every collaborator is resolved through the
dataset_crud module object at call time (bottom import,
do not move), so the quota helpers datasets wires into
dataset_crud at import time, and every patch seam on
dataset_crud, govern these bodies exactly as they did
when the bodies were resident. dataset_crud re-exports
all three names by import binding; identity holds at
every hop (leaf is dataset_crud is datasets is store).

Patch asymmetry: patch dataset_create for the create
bodies; patching a name on dataset_crud replaces only
the re-export binding, while patching a collaborator on
dataset_crud (the wired quota helpers, _utc_now,
_connect, _audit, the create-token helpers) governs
these bodies exactly as before.

The moved functions pickle under the dataset_create
path, which did not exist before; old-path pickles
resolve via the dataset_crud re-export, and new-path
pickles would not unpickle on a pre-UT rollback build.
No application module uses pickle at runtime.
"""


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
    _crud.engine.validate_contract(contract, name=name)
    _crud._check_dataset_quota(conn, user_id)
    workspace_id = _crud._personal_workspace_id(conn, user_id)
    contract_json = _crud.json.dumps(contract)
    now = _crud._utc_now()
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
    is_sample = _crud._is_sample_contract(contract)
    if is_sample:
        metadata = {**metadata, "sample": True}
    _crud._audit(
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
        with _crud.events.isolated(conn):
            _crud.events.contract_saved(
                conn, user_id, dataset_id, clone=event_type == "contract_cloned"
            )
    return dataset_id


def create_dataset(db_path, user_id, name, contract) -> int:
    with _crud._connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _crud._insert_dataset(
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
        return _crud.create_dataset(db_path, user_id, name, contract), "created"
    payload = {"name": name, "contract": contract}
    if kind != "builder":
        payload = {"kind": kind, **payload}
    fingerprint, candidates = _crud._create_fingerprint_candidates(
        secret, previous_secret, kind, user_id, payload,
        key_id=key_id, previous_key_id=previous_key_id,
        now=now)
    with _crud._connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        claimed = _crud._claim_create_token(
            conn, user_id, token, candidates, kind)
        if claimed is not None:
            return claimed
        dataset_id = _crud._insert_dataset(
            conn, user_id, name, contract, user_id,
            "contract_created",
        )
        _crud._record_create_token(
            conn, user_id, token, dataset_id, fingerprint, kind)
        return dataset_id, "created"


# Bottom import, do not move: dataset_crud imports this
# module to re-export the create group, so this module can
# only bind the dataset_crud module object after its own
# definitions exist. Attribute access happens at call
# time, when dataset_crud is fully initialized.
import dataset_crud as _crud  # noqa: E402,F401
