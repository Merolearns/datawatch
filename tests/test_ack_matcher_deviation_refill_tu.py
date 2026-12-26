"""Track TU pins: the refill phase of the aggregate
deviation-cap pass lives in ack_matcher_deviation_refill,
re-exported identically by ack_matcher_deviation_cap.
The demotion phase and apply_aggregate_deviation_cap
itself stay resident in ack_matcher_deviation_cap, and
the ack_matcher_finalize seam is unchanged: patching
ack_matcher_finalize.apply_aggregate_deviation_cap
intercepts the finalize pass, patching the leaf or the
resident refill binding does not.
"""
import pickle
import subprocess
import sys
from decimal import Decimal
from types import SimpleNamespace

import ack_matcher_deviation_cap as resident
import ack_matcher_deviation_refill as leaf
import ack_matcher_finalize
import ack_matcher_sections

D = Decimal


def _info(column="c", rule="r", created="2026-01-01",
          credited_at=None):
    return {
        "guard_reasons": {},
        "column": column,
        "rule": rule,
        "ack_created_at": created,
        "refill_credited_at": credited_at,
    }


def _state(**kw):
    matches = SimpleNamespace(
        acknowledged_total=kw.get("acknowledged_total", 0),
        refill_credited=[],
    )
    return SimpleNamespace(
        matches=matches,
        ack_info=kw["ack_info"],
        credited_keys=kw.get("credited_keys", {}),
        aggregate_excess_keys=kw.get(
            "aggregate_excess_keys", {}
        ),
        deviation_by_key=kw.get("deviation_by_key", {}),
        aggregate_cap=kw.get("aggregate_cap"),
        aggregate_deviation_cap=kw[
            "aggregate_deviation_cap"
        ],
        slot_queue_times=kw.get("slot_queue_times"),
    )


def _tally_recorder():
    calls = []

    def tally(ack_id, reason, delta):
        calls.append((ack_id, reason, delta))

    return calls, tally


def test_refill_reexport_identity():
    assert (
        resident.refill_deviation_headroom
        is leaf.refill_deviation_headroom
    )


def test_refill_module_home():
    assert (
        leaf.refill_deviation_headroom.__module__
        == "ack_matcher_deviation_refill"
    )


def test_apply_stays_resident():
    assert (
        resident.apply_aggregate_deviation_cap.__module__
        == "ack_matcher_deviation_cap"
    )
    assert (
        ack_matcher_finalize.apply_aggregate_deviation_cap
        is resident.apply_aggregate_deviation_cap
    )


def test_leaf_binds_sections_slot_queue_identically():
    assert leaf._slot_queue is ack_matcher_sections._slot_queue


def test_leaf_import_isolated_subprocess():
    code = (
        "import sys; import ack_matcher_deviation_refill; "
        "assert 'ack_matcher_deviation_cap' not in sys.modules; "
        "assert 'ack_matcher_finalize' not in sys.modules; "
        "assert 'ack_matcher' not in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "ok"


def test_refill_pickle_by_leaf_path():
    blob = pickle.dumps(
        leaf.refill_deviation_headroom, protocol=2
    )
    assert (
        pickle.loads(blob) is leaf.refill_deviation_headroom
    )


def test_refill_noop_without_aggregate_cap():
    state = _state(
        ack_info={1: _info()},
        credited_keys={1: ["k1"]},
        deviation_by_key={"k1": [(1, D("1"))]},
        aggregate_deviation_cap=D("10"),
    )
    calls, tally = _tally_recorder()
    promoted = []
    leaf.refill_deviation_headroom(
        state, tally, [], promoted, {}, D("1"),
        {"k1": [(1, D("1"))]},
    )
    assert promoted == []
    assert calls == []


def test_refill_round_trip_promotes_in_slot_order():
    state = _state(
        acknowledged_total=8,
        ack_info={
            1: _info(),
            2: _info(created="2026-01-02"),
            3: _info(created="2026-01-03"),
        },
        aggregate_excess_keys={2: ["e1", "e2"], 3: ["e3"]},
        aggregate_cap=9,
        aggregate_deviation_cap=D("10"),
    )
    calls, tally = _tally_recorder()
    promoted = []
    remaining = {
        "e1": [(2, D("1"))], "e2": [(2, D("1"))],
        "e3": [(3, D("1"))],
    }
    leaf.refill_deviation_headroom(
        state, tally, [], promoted, {}, D("8"), remaining,
    )
    assert promoted == ["e1"]
    assert calls == [(2, "aggregate_cap", -1)]
    assert state.matches.refill_credited == [2]


def test_refill_skips_candidate_over_deviation_cap():
    state = _state(
        acknowledged_total=8,
        ack_info={
            1: _info(),
            2: _info(created="2026-01-02"),
        },
        aggregate_excess_keys={2: ["e1"]},
        aggregate_cap=11,
        aggregate_deviation_cap=D("8.5"),
    )
    calls, tally = _tally_recorder()
    promoted = []
    leaf.refill_deviation_headroom(
        state, tally, [], promoted, {}, D("8"),
        {"e1": [(2, D("1"))]},
    )
    assert promoted == []
    assert calls == []
    assert state.ack_info[2]["guard_reasons"] == {
        "aggregate_deviation_cap": 1
    }


def test_full_pass_round_trip_through_resident():
    state = _state(
        acknowledged_total=8,
        ack_info={
            1: _info(),
            2: _info(created="2026-01-02"),
            3: _info(created="2026-01-03"),
        },
        credited_keys={1: ["k1"]},
        aggregate_excess_keys={2: ["e1", "e2"], 3: ["e3"]},
        deviation_by_key={
            "k1": [(1, D("8"))],
            "e1": [(2, D("1"))], "e2": [(2, D("1"))],
            "e3": [(3, D("1"))],
        },
        aggregate_cap=9,
        aggregate_deviation_cap=D("10"),
    )
    calls, tally = _tally_recorder()
    demoted, promoted = [], []
    resident.apply_aggregate_deviation_cap(
        state, tally, demoted, promoted, {}
    )
    assert demoted == []
    assert promoted == ["e1"]
    assert calls == [(2, "aggregate_cap", -1)]


def test_full_pass_demotion_still_resident_behavior():
    state = _state(
        ack_info={1: _info(), 2: _info()},
        credited_keys={1: ["k1", "k2"], 2: ["k3"]},
        deviation_by_key={
            "k1": [(1, D("5"))], "k2": [(1, D("3"))],
            "k3": [(2, D("4"))],
        },
        aggregate_deviation_cap=D("6"),
    )
    calls, tally = _tally_recorder()
    demoted, promoted = [], []
    resident.apply_aggregate_deviation_cap(
        state, tally, demoted, promoted, {}
    )
    assert demoted == ["k1", "k3"]
    assert calls == [
        (1, "aggregate_deviation_cap", 1),
        (2, "aggregate_deviation_cap", 1),
    ]


def test_leaf_patch_does_not_rebind_resident(monkeypatch):
    def boom(*args):
        raise AssertionError("leaf patch reached resident")

    monkeypatch.setattr(
        leaf, "refill_deviation_headroom", boom
    )
    state = _state(
        ack_info={1: _info()},
        credited_keys={1: ["k1"]},
        deviation_by_key={"k1": [(1, D("1"))]},
        aggregate_deviation_cap=D("10"),
    )
    calls, tally = _tally_recorder()
    demoted, promoted = [], []
    resident.apply_aggregate_deviation_cap(
        state, tally, demoted, promoted, {}
    )
    assert demoted == [] and promoted == []


def test_resident_patch_governs_pass(monkeypatch):
    seen = []

    def stub(*args):
        seen.append(args)

    monkeypatch.setattr(
        resident, "refill_deviation_headroom", stub
    )
    state = _state(
        acknowledged_total=3,
        ack_info={1: _info()},
        credited_keys={1: ["k1"]},
        aggregate_excess_keys={},
        deviation_by_key={"k1": [(1, D("2"))]},
        aggregate_cap=5,
        aggregate_deviation_cap=D("10"),
    )
    calls, tally = _tally_recorder()
    resident.apply_aggregate_deviation_cap(
        state, tally, [], [], {}
    )
    assert len(seen) == 1
    assert seen[0][5] == D("2")


def test_finalize_patch_does_not_rebind_resident(
    monkeypatch,
):
    def stub(*args):
        return None

    monkeypatch.setattr(
        ack_matcher_finalize,
        "apply_aggregate_deviation_cap",
        stub,
    )
    assert (
        resident.apply_aggregate_deviation_cap
        is not stub
    )
    assert (
        leaf.refill_deviation_headroom.__module__
        == "ack_matcher_deviation_refill"
    )


def _own_nodes(fn):
    """AST nodes of a function body, not descending
    into nested function definitions."""
    import ast

    stack = list(fn.body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _fn(tree, name):
    import ast

    return next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == name
    )


def test_leaf_never_rebinds_parameters_except_total():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(leaf))
    fn = _fn(tree, "refill_deviation_headroom")
    params = {
        "state", "tally", "demoted", "promoted",
        "promoted_counts", "total",
        "remaining_deviations",
    }
    for node in _own_nodes(fn):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target]
            )
            for target in targets:
                assert not (
                    isinstance(target, ast.Name)
                    and target.id in params
                ), target.id
        if isinstance(node, ast.AugAssign):
            assert not (
                isinstance(node.target, ast.Name)
                and node.target.id in params
                and node.target.id != "total"
            )


def test_leaf_returns_no_value():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(leaf))
    fn = _fn(tree, "refill_deviation_headroom")
    for node in _own_nodes(fn):
        if isinstance(node, ast.Return):
            assert node.value is None


def test_resident_call_is_last_and_writes_no_state():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(resident))
    fn = _fn(tree, "apply_aggregate_deviation_cap")
    last = fn.body[-1]
    assert isinstance(last, ast.Expr)
    assert isinstance(last.value, ast.Call)
    assert (
        last.value.func.id == "refill_deviation_headroom"
    )
    for node in _own_nodes(fn):
        if isinstance(
            node, (ast.Assign, ast.AugAssign, ast.AnnAssign)
        ):
            targets = (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target]
            )
            for target in targets:
                assert not isinstance(
                    target, ast.Attribute
                )


def test_state_fields_identical_through_demoting_pass():
    cap = 9
    excess = {2: ["e1"]}
    slot_times = {}
    state = _state(
        acknowledged_total=8,
        ack_info={
            1: _info(), 2: _info(created="2026-01-02"),
        },
        credited_keys={1: ["k1", "k2"]},
        aggregate_excess_keys=excess,
        deviation_by_key={
            "k1": [(1, D("9"))], "k2": [(1, D("1"))],
            "e1": [(2, D("1"))],
        },
        aggregate_cap=cap,
        aggregate_deviation_cap=D("5"),
        slot_queue_times=slot_times,
    )
    matches_before = state.matches
    calls, tally = _tally_recorder()
    demoted, promoted = [], []
    resident.apply_aggregate_deviation_cap(
        state, tally, demoted, promoted, {}
    )
    assert demoted == ["k1"]
    assert state.matches is matches_before
    assert state.aggregate_cap is cap
    assert state.aggregate_excess_keys is excess
    assert state.slot_queue_times is slot_times


def test_refill_leaves_demoted_counts_and_map_untouched():
    state = _state(
        acknowledged_total=8,
        ack_info={
            1: _info(),
            2: _info(created="2026-01-02"),
        },
        aggregate_excess_keys={2: ["e1", "e2"]},
        aggregate_cap=10,
        aggregate_deviation_cap=D("10"),
    )
    calls, tally = _tally_recorder()
    demoted = ["x"]
    counts = {2: 1}
    remaining = {
        "e1": [(2, D("1"))], "e2": [(2, D("1"))],
    }
    promoted = []
    leaf.refill_deviation_headroom(
        state, tally, demoted, promoted, counts, D("8"),
        remaining,
    )
    assert demoted == ["x"]
    assert counts == {2: 1}
    assert remaining == {
        "e1": [(2, D("1"))], "e2": [(2, D("1"))],
    }
    assert promoted == ["e2"]


def test_apply_pickle_by_resident_path():
    blob = pickle.dumps(
        resident.apply_aggregate_deviation_cap,
        protocol=2,
    )
    assert (
        pickle.loads(blob)
        is resident.apply_aggregate_deviation_cap
    )
