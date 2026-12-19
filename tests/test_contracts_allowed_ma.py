"""Track MA pins: warning allowed-value suggestions in a leaf.

The latest-run warning allowed-value suggestions and the guarded
one-click add moved verbatim from contracts.py into the leaf
module contract_allowed.py. contracts and store re-export both
names identically, so callers are unchanged. contract_allowed is
canonical for patching these functions.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import contract_allowed
import contracts
import monitor
import store

MOVED_NAMES = ["warning_allowed_suggestions", "add_allowed_value"]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel",
            "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
WARN_ONLY = "order_id,channel,amount\n1,partner,10\n2,web,5\n"


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 2
    for name in MOVED_NAMES:
        assert getattr(contracts, name) is getattr(contract_allowed, name), name
        assert getattr(store, name) is getattr(contract_allowed, name), name


def test_leaf_helpers_are_the_shared_objects():
    assert contract_allowed._connect is contracts._connect
    assert contract_allowed._audit is contracts._audit
    assert contract_allowed._utc_now is contracts._utc_now
    assert contract_allowed._owned_dataset is contracts._owned_dataset


def test_leaf_does_not_import_contracts_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import contract_allowed; "
        "assert 'contracts' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_suggestion_and_add_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv", source="manual")

    suggestions = contract_allowed.warning_allowed_suggestions(
        db, dataset_id, CONTRACT
    )
    assert [s["value"] for s in suggestions] == ["partner"]
    assert suggestions[0]["column"] == "channel"
    assert suggestions[0]["count"] == 1

    version, error = contract_allowed.add_allowed_value(
        db, dataset_id, user_id, "channel", "partner"
    )
    assert error is None and version == 2

    # The added value is in the current contract and no longer
    # suggested; adding it again is refused.
    saved = store.get_dataset(db, dataset_id)["contract"]
    channel = [c for c in saved["columns"] if c["name"] == "channel"][0]
    assert "partner" in channel["allowed"]
    assert contract_allowed.warning_allowed_suggestions(
        db, dataset_id, saved
    ) == []
    again, error = contract_allowed.add_allowed_value(
        db, dataset_id, user_id, "channel", "partner"
    )
    assert again is None and "already allowed" in error

    # Guards still bite through the leaf: unknown column, and a
    # non-owner gets the not-found error.
    _v, error = contract_allowed.add_allowed_value(
        db, dataset_id, user_id, "nope", "x"
    )
    assert error and "not in the current contract" in error
    other_id = store.create_user(db, "other", "hash")
    _v, error = contract_allowed.add_allowed_value(
        db, dataset_id, other_id, "channel", "store2"
    )
    assert error == "Dataset not found."


def test_moved_functions_pickle_by_leaf_path():
    for name in MOVED_NAMES:
        fn = getattr(contract_allowed, name)
        assert fn.__module__ == "contract_allowed"
        assert pickle.loads(pickle.dumps(fn)) is fn
