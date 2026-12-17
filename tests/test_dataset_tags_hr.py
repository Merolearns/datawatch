"""Track HR pins: dataset tags in their own leaf module.

The dataset tag helpers moved verbatim from webhook_email_tags.py
into dataset_tags.py. webhook_email_tags and store re-export every
moved name identically, so callers are unchanged. dataset_tags is
canonical for patching the moved names and constants.
"""

import subprocess
import sys
from pathlib import Path

import dataset_tags
import store
import webhook_email_tags

MOVED_NAMES = [
    "MAX_TAGS_PER_DATASET", "MAX_TAG_LENGTH", "_init_tags",
    "normalize_tag", "list_dataset_tags", "add_dataset_tags",
    "remove_dataset_tag",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 7
    for name in MOVED_NAMES:
        assert getattr(dataset_tags, name) is getattr(
            webhook_email_tags, name), name
        assert getattr(dataset_tags, name) is getattr(
            store, name), name
    assert dataset_tags.MAX_TAGS_PER_DATASET == 10
    assert dataset_tags.MAX_TAG_LENGTH == 32


def test_leaf_does_not_import_resident_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import dataset_tags; "
        "assert 'webhook_email_tags' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_normalize_tag_round_trip():
    assert dataset_tags.normalize_tag(" Acme Corp ") == "acme-corp"
    assert dataset_tags.normalize_tag("Q1_2026") == "q1-2026"
    assert dataset_tags.normalize_tag("") is None
    assert dataset_tags.normalize_tag("x" * 33) is None
    assert dataset_tags.normalize_tag(None) is None


def test_tags_round_trip(tmp_path):
    db = str(tmp_path / "hr.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)

    added, error = dataset_tags.add_dataset_tags(
        db, dataset_id, user_id, ["Client A", "q1_2026"])
    assert error is None
    assert added == ["client-a", "q1-2026"]
    assert dataset_tags.list_dataset_tags(db, dataset_id) == [
        "client-a", "q1-2026"]
    assert dataset_tags.remove_dataset_tag(
        db, dataset_id, user_id, "Client A") is True
    assert dataset_tags.list_dataset_tags(db, dataset_id) == ["q1-2026"]
    # Another owner cannot tag or untag the dataset.
    other_id = store.create_user(db, "other", "hash")
    assert dataset_tags.add_dataset_tags(
        db, dataset_id, other_id, ["nope"]) == (None, None)
    assert dataset_tags.remove_dataset_tag(
        db, dataset_id, other_id, "q1-2026") is False
