"""Track HC pins: group rename pairing lives in cross_rename."""

import subprocess
import sys

import cross_aggregate
import cross_rename
import cross_rules
import engine

NAMES = (
    "_normalize_group_name",
    "_edit_distance",
    "group_names_look_alike",
    "pair_group_renames",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(cross_rename, name)
        assert getattr(cross_aggregate, name) is leaf
        assert getattr(cross_rules, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_imports_without_aggregate():
    code = (
        "import sys; import cross_rename; "
        "assert 'cross_aggregate' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pairing_round_trip():
    assert cross_rename._normalize_group_name("North-West") == "north west"
    assert cross_rename._edit_distance("north", "nroth") == 1
    assert cross_rename.group_names_look_alike("North", "Nroth")
    assert not cross_rename.group_names_look_alike("Warehouse 9", "Warehouse 8")
    pairs = cross_rename.pair_group_renames(["North"], ["Nroth", "South"])
    assert pairs == {"North": "Nroth"}


def test_ambiguous_pairing_refused():
    pairs = cross_aggregate.pair_group_renames(["North"], ["Nroth", "Nrth"])
    assert pairs == {}
