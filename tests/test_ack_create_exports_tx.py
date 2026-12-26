"""Pin tests for the track TX create bindings leaf.

ack_create_exports binds the five track FP names from
ack_create; acks re-exports them from the leaf and store
keeps resolving them through acks. These pins hold the
identity chain (leaf is canonical is acks is store), the
canonical module homes, the leaf isolation, the pickle
resolution, the behavior round trips, and the patch
asymmetry in both directions.
"""

import os
import pickle
import subprocess
import sys

import ack_attribution
import ack_create
import ack_create_exports
import ack_create_perform
import ack_list_revoke
import acks
import store
import store_init

NAMES = (
    "_cross_rule_attributed_columns",
    "_warning_group_is_acknowledgeable",
    "create_warning_acknowledgement",
    "list_warning_acknowledgements",
    "revoke_warning_acknowledgement",
)

CANONICAL = {
    "_cross_rule_attributed_columns": ack_attribution,
    "_warning_group_is_acknowledgeable": ack_attribution,
    "create_warning_acknowledgement": ack_create_perform,
    "list_warning_acknowledgements": ack_list_revoke,
    "revoke_warning_acknowledgement": ack_list_revoke,
}


def test_leaf_binds_ack_create_objects():
    for name in NAMES:
        assert getattr(ack_create_exports, name) is getattr(
            ack_create, name
        )


def test_identity_chain_leaf_acks_store():
    for name in NAMES:
        canonical = getattr(CANONICAL[name], name)
        assert getattr(ack_create_exports, name) is canonical
        assert getattr(acks, name) is canonical
        assert getattr(store, name) is canonical


def test_canonical_module_homes():
    for name in NAMES:
        assert getattr(ack_create_exports, name).__module__ == (
            CANONICAL[name].__name__
        )


def test_leaf_isolation_subprocess():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys\n"
        "import ack_create_exports\n"
        "assert 'acks' not in sys.modules, 'acks leaked'\n"
        "assert 'store' not in sys.modules, 'store leaked'\n"
        "print('isolated')\n"
    )
    env = dict(os.environ, PYTHONPATH=root)
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=root, env=env,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_canonical_path():
    for name in NAMES:
        canonical = getattr(CANONICAL[name], name)
        blob = pickle.dumps(canonical, protocol=2)
        assert pickle.loads(blob) is canonical


def test_pickle_by_leaf_acks_store_paths():
    for name in NAMES:
        canonical = getattr(CANONICAL[name], name)
        for module in (ack_create_exports, acks, store):
            blob = pickle.dumps(getattr(module, name), protocol=2)
            assert pickle.loads(blob) is canonical


def _fresh_db(tmp_path):
    db_path = str(tmp_path / "tx.db")
    store_init.init_db(db_path)
    return db_path


def test_list_round_trip_unowned(tmp_path):
    db_path = _fresh_db(tmp_path)
    for module in (ack_create_exports, acks, store):
        assert (
            module.list_warning_acknowledgements(db_path, 999, 1)
            is None
        )


def test_revoke_round_trip_unowned(tmp_path):
    db_path = _fresh_db(tmp_path)
    for module in (ack_create_exports, acks, store):
        assert (
            module.revoke_warning_acknowledgement(db_path, 1, 999, 1)
            is False
        )


def test_create_round_trip_unowned(tmp_path):
    db_path = _fresh_db(tmp_path)
    for module in (ack_create_exports, acks, store):
        result = module.create_warning_acknowledgement(
            db_path, 999, 1, "amount", "range"
        )
        assert result == (None, "Dataset not found.")


def test_cross_rule_attributed_columns_round_trip():
    cases = [
        ({"kind": "compare", "left": "a", "right": "b"}, {"a"}),
        ({"kind": "date_order", "left": "a", "right": "b"}, {"b"}),
        ({"kind": "row_count_band"}, {""}),
        ({"kind": "unknown_kind"}, set()),
    ]
    for rule, expected in cases:
        assert (
            ack_create_exports._cross_rule_attributed_columns(rule)
            == expected
        )
        assert store._cross_rule_attributed_columns(rule) == expected


def test_warning_group_is_acknowledgeable_round_trip():
    contract = {
        "cross_rules": [
            {
                "kind": "compare",
                "severity": "warning",
                "left": "a",
                "right": "b",
            }
        ],
        "columns": [],
    }
    for module in (ack_create_exports, acks, store):
        fn = module._warning_group_is_acknowledgeable
        assert fn(contract, "a", "compare") is True
        assert fn(contract, "b", "compare") is False
        assert fn(contract, "a", "range") is False


def test_patch_on_acks_does_not_rebind_store_or_leaf(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(acks, "create_warning_acknowledgement", sentinel)
    assert acks.create_warning_acknowledgement is sentinel
    assert store.create_warning_acknowledgement is (
        ack_create_perform.create_warning_acknowledgement
    )
    assert ack_create_exports.create_warning_acknowledgement is (
        ack_create_perform.create_warning_acknowledgement
    )


def test_patch_on_leaf_does_not_rebind_acks_or_store(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        ack_create_exports, "list_warning_acknowledgements", sentinel
    )
    assert ack_create_exports.list_warning_acknowledgements is sentinel
    assert acks.list_warning_acknowledgements is (
        ack_list_revoke.list_warning_acknowledgements
    )
    assert store.list_warning_acknowledgements is (
        ack_list_revoke.list_warning_acknowledgements
    )


def test_patch_on_store_does_not_rebind_leaf_or_acks(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(store, "revoke_warning_acknowledgement", sentinel)
    assert store.revoke_warning_acknowledgement is sentinel
    assert acks.revoke_warning_acknowledgement is (
        ack_list_revoke.revoke_warning_acknowledgement
    )
    assert ack_create_exports.revoke_warning_acknowledgement is (
        ack_list_revoke.revoke_warning_acknowledgement
    )
