"""Track RA pins: the acknowledgement growth guard group
(ceiling constants, the near-ceiling check, the ceiling
derivation, and the aggregate cap derivation) lives in the
ack_growth leaf; ack_core re-exports every name so the chain
leaf, ack_core, acks, store holds identity.
"""

import pickle
import subprocess
import sys

import ack_core
import ack_growth
import acks
import store

CONSTANTS = (
    "ACK_GROWTH_MULTIPLIER",
    "ACK_GROWTH_HEADROOM",
    "MAX_ACK_CEILING",
    "ACK_NEAR_CEILING_SHARE",
    "MAX_ACK_AGGREGATE_CAP",
)
FUNCTIONS = ("ack_near_ceiling", "ack_ceiling_for", "ack_aggregate_cap_for")


def test_reexport_identity_chain():
    for name in CONSTANTS + FUNCTIONS:
        leaf_obj = getattr(ack_growth, name)
        assert getattr(ack_core, name) is leaf_obj
        assert getattr(acks, name) is leaf_obj
        assert getattr(store, name) is leaf_obj


def test_module_home():
    for name in FUNCTIONS:
        assert getattr(ack_growth, name).__module__ == "ack_growth"


def test_constant_values():
    assert ack_growth.ACK_GROWTH_MULTIPLIER == 2
    assert ack_growth.ACK_GROWTH_HEADROOM == 10
    assert ack_growth.MAX_ACK_CEILING == 1_000_000
    assert ack_growth.ACK_NEAR_CEILING_SHARE == 0.8
    assert ack_growth.MAX_ACK_AGGREGATE_CAP == 100_000_000


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import ack_growth;"
        " assert 'ack_core' not in sys.modules;"
        " assert 'acks' not in sys.modules;"
        " print(ack_growth.ack_ceiling_for(5))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "15"


def test_pickle_by_leaf_path():
    for name in FUNCTIONS:
        fn = getattr(ack_growth, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in FUNCTIONS:
        payload = ("cack_core\n" + name + "\n.").encode()
        assert pickle.loads(payload) is getattr(ack_growth, name)


def test_ceiling_for_round_trip():
    # Greater of twice the observed count or observed plus ten.
    assert ack_growth.ack_ceiling_for(0) == 10
    assert ack_growth.ack_ceiling_for(5) == 15
    assert ack_growth.ack_ceiling_for(10) == 20
    assert ack_growth.ack_ceiling_for(100) == 200


def test_near_ceiling_round_trip():
    assert ack_growth.ack_near_ceiling(
        {"ceiling": 100, "last_matched_count": 80}
    ) is True
    assert ack_growth.ack_near_ceiling(
        {"ceiling": 100, "last_matched_count": 79}
    ) is False
    assert ack_growth.ack_near_ceiling(
        {"ceiling": None, "last_matched_count": 80}
    ) is False
    assert ack_growth.ack_near_ceiling(
        {"ceiling": 100, "last_matched_count": None}
    ) is False
    assert ack_growth.ack_near_ceiling({}) is False


def test_aggregate_cap_owner_wins():
    acks_in = [{"ceiling": 30, "observed_count": 10}]
    assert ack_growth.ack_aggregate_cap_for(7, acks_in) == 7
    assert ack_growth.ack_aggregate_cap_for(0, []) == 0


def test_aggregate_cap_none_cases():
    assert ack_growth.ack_aggregate_cap_for(None, []) is None
    legacy = [{"ceiling": None, "observed_count": 10}]
    assert ack_growth.ack_aggregate_cap_for(None, legacy) is None
    legacy2 = [{"ceiling": 30, "observed_count": None}]
    assert ack_growth.ack_aggregate_cap_for(None, legacy2) is None


def test_aggregate_cap_single_keeps_own_ceiling():
    single = [{"ceiling": 500, "observed_count": 10}]
    # Derived would be 10 + max(10, 2) = 20; the single
    # acknowledgement keeps its own ceiling instead.
    assert ack_growth.ack_aggregate_cap_for(None, single) == 500


def test_aggregate_cap_derived_from_reviewed_volume():
    pair = [
        {"ceiling": 200, "observed_count": 100},
        {"ceiling": 200, "observed_count": 100},
    ]
    # Reviewed 200, headroom max(10, 50) = 50, derived 250.
    assert ack_growth.ack_aggregate_cap_for(None, pair) == 250
    small = [
        {"ceiling": 20, "observed_count": 4},
        {"ceiling": 20, "observed_count": 4},
    ]
    # Reviewed 8, headroom max(10, 2) = 10, derived 18.
    assert ack_growth.ack_aggregate_cap_for(None, small) == 18


def test_patch_seam_leaf_governs(monkeypatch):
    monkeypatch.setattr(ack_growth, "ACK_GROWTH_HEADROOM", 100)
    assert ack_growth.ack_ceiling_for(5) == 105
    assert ack_core.ack_ceiling_for(5) == 105


def test_patch_seam_core_rebinding_does_not_reach_leaf(monkeypatch):
    monkeypatch.setattr(ack_core, "ACK_GROWTH_HEADROOM", 100)
    # The leaf reads its own globals; the ack_core binding is a
    # re-export copy, so the derivation is unchanged.
    assert ack_growth.ack_ceiling_for(5) == 15
    assert ack_core.ack_ceiling_for(5) == 15
