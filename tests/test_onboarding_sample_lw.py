"""Track LW pins: sample dataset creation lives in onboarding_sample.

The labeled fictional demo contract and rows, and the idempotent
create-or-reuse flow behind them, moved verbatim out of
onboarding.py. onboarding re-exports every moved name, so these
pins prove the re-exports are the identical objects, the leaf never
imports onboarding back, and a create/find round trip behaves as
before.
"""

import pickle
import subprocess
import sys

import onboarding
import onboarding_sample
import store

MOVED = [
    "SAMPLE_DATASET_NAME",
    "SAMPLE_FILENAME",
    "SAMPLE_CONTRACT",
    "SAMPLE_CSV",
    "_sample_lock",
    "is_sample_dataset",
    "find_sample_dataset",
    "_run_sample",
    "create_sample_dataset",
]


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(onboarding, name) is getattr(onboarding_sample, name), name


def test_leaf_does_not_import_onboarding():
    code = (
        "import sys\n"
        "import onboarding_sample\n"
        "assert 'onboarding' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_sample_create_find_round_trip(tmp_path):
    db = str(tmp_path / "lw.db")
    store.init_db(db)
    user_id = store.create_user(db, "lw-user", "password123")

    dataset_id, run_id, created, result = (
        onboarding_sample.create_sample_dataset(db, user_id)
    )
    assert created is True
    assert run_id is not None
    assert result is not None

    again_id, again_run, again_created, _ = (
        onboarding_sample.create_sample_dataset(db, user_id)
    )
    assert again_created is False
    assert again_id == dataset_id
    assert again_run == run_id

    found = onboarding_sample.find_sample_dataset(db, user_id)
    assert found is not None
    assert found["id"] == dataset_id
    assert onboarding_sample.is_sample_dataset(found) is True
    assert onboarding_sample.is_sample_dataset({"contract": {}}) is False
    assert onboarding_sample.is_sample_dataset(None) is False


def test_moved_function_pickles_by_leaf_path():
    payload = pickle.dumps(onboarding_sample.create_sample_dataset)
    assert b"onboarding_sample" in payload
    restored = pickle.loads(payload)
    assert restored is onboarding_sample.create_sample_dataset


def test_pre_move_pickle_path_resolves_through_reexport():
    # A pickle written before the move names the function by its old
    # module path. It must still resolve, through the onboarding
    # re-export, to the identical leaf function: the re-export is
    # load-bearing for old pickles and must not be removed.
    legacy = b"conboarding\ncreate_sample_dataset\n."
    assert pickle.loads(legacy) is onboarding_sample.create_sample_dataset
