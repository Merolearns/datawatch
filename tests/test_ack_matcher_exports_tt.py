"""Track TT pins: the matcher binding group of the acks
facade lives in ack_matcher_exports.py.

The leaf binds the identical objects ack_matcher binds;
acks re-exports them from the leaf and store keeps
resolving them through acks, so the identity chain leaf
is canonical is acks is store holds at every hop. The
bodies stay in their canonical modules (ack_active and
ack_matcher_factory); patch them there.
"""

import os
import pickle
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

import ack_active
import ack_core
import ack_matcher
import ack_matcher_exports
import ack_matcher_factory
import ack_schema
import acks
import store

NAMES = (
    "_ack_status",
    "_ack_is_active",
    "active_warning_acknowledgements",
    "warning_acknowledgement_matcher",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_leaf_binds_ack_matcher_objects():
    for name in NAMES:
        assert getattr(ack_matcher_exports, name) is getattr(
            ack_matcher, name
        )


def test_identity_chain_leaf_is_acks_is_store():
    for name in NAMES:
        assert getattr(ack_matcher_exports, name) is getattr(acks, name)
        assert getattr(acks, name) is getattr(store, name)


def test_canonical_module_homes():
    assert ack_matcher_exports._ack_status.__module__ == "ack_active"
    assert ack_matcher_exports._ack_is_active.__module__ == "ack_active"
    assert (
        ack_matcher_exports.active_warning_acknowledgements.__module__
        == "ack_active"
    )
    assert (
        ack_matcher_exports.warning_acknowledgement_matcher.__module__
        == "ack_matcher_factory"
    )


def test_leaf_binds_canonical_objects_directly():
    assert ack_matcher_exports._ack_status is ack_active._ack_status
    assert ack_matcher_exports._ack_is_active is ack_active._ack_is_active
    assert (
        ack_matcher_exports.active_warning_acknowledgements
        is ack_active.active_warning_acknowledgements
    )
    assert (
        ack_matcher_exports.warning_acknowledgement_matcher
        is ack_matcher_factory.warning_acknowledgement_matcher
    )


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matcher_exports\n"
        "assert 'acks' not in sys.modules, 'acks loaded'\n"
        "assert 'store' not in sys.modules, 'store loaded'\n"
        "assert 'ack_matcher' in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": ROOT},
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_canonical_path_protocol_2():
    for name in NAMES:
        fn = getattr(ack_matcher, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def test_pickle_by_leaf_path_protocol_2():
    code = (
        "import pickle\n"
        "import ack_matcher_exports as leaf\n"
        "for name in ('_ack_status', '_ack_is_active',\n"
        "             'active_warning_acknowledgements',\n"
        "             'warning_acknowledgement_matcher'):\n"
        "    fn = getattr(leaf, name)\n"
        "    fn.__module__ = 'ack_matcher_exports'\n"
        "    restored = pickle.loads(pickle.dumps(fn, protocol=2))\n"
        "    assert restored is fn, name\n"
        "print('leaf pickles ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": ROOT},
    )
    assert out.returncode == 0, out.stderr
    assert "leaf pickles ok" in out.stdout


def _status_battery(fn_status, fn_active):
    base = {
        "revoked_at": None,
        "consumed_at": None,
        "contract_version_id": 3,
        "expires_at": None,
    }
    now = "2026-06-01T00:00:00+00:00"
    cases = [
        (dict(base), "active", True),
        (dict(base, revoked_at="2026-01-01T00:00:00+00:00"),
         "revoked", False),
        (dict(base, consumed_at="2026-01-01T00:00:00+00:00"),
         "used", False),
        (dict(base, contract_version_id=9),
         "contract changed", False),
        (dict(base, expires_at="2026-01-01T00:00:00+00:00"),
         "expired", False),
        (dict(base, expires_at="2999-01-01T00:00:00+00:00"),
         "active", True),
    ]
    return [
        (fn_status(row, 3, now), fn_active(row, 3, now), want, want_active)
        for row, want, want_active in cases
    ]


def test_status_round_trip_through_store():
    results = _status_battery(store._ack_status, store._ack_is_active)
    for got, got_active, want, want_active in results:
        assert got == want
        assert got_active is want_active


def test_status_round_trip_through_leaf_matches_store():
    leaf_results = _status_battery(
        ack_matcher_exports._ack_status,
        ack_matcher_exports._ack_is_active,
    )
    store_results = _status_battery(store._ack_status, store._ack_is_active)
    assert leaf_results == store_results


def _seeded_db(tmp):
    db = os.path.join(tmp, "pins.db")
    conn = ack_core._connect(db)
    ack_schema._init_warning_acknowledgements(conn)
    cols = [
        r[1]
        for r in conn.execute("PRAGMA table_info(warning_acknowledgements)")
        if r[1] != "id"
    ]

    def fill(**over):
        row = {c: "" for c in cols}
        row.update(over)
        if not row["revoked_at"]:
            row["revoked_at"] = None
        if not row["consumed_at"]:
            row["consumed_at"] = None
        return row

    rows = [
        fill(dataset_id=7, contract_version_id=3, expires_at=None),
        fill(dataset_id=7, contract_version_id=3,
             revoked_at="2026-01-01T00:00:00+00:00"),
        fill(dataset_id=7, contract_version_id=3,
             expires_at="2020-01-01T00:00:00+00:00"),
        fill(dataset_id=8, contract_version_id=3, expires_at=None),
    ]
    for r in rows:
        conn.execute(
            "INSERT INTO warning_acknowledgements (%s) VALUES (%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [r[c] for c in cols],
        )
    conn.commit()
    return db


def test_active_list_round_trip_through_store():
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        db = _seeded_db(tmp)
        got = store.active_warning_acknowledgements(
            db, 7, 3, now=datetime(2026, 6, 1, tzinfo=timezone.utc)
        )
    assert len(got) == 1
    assert got[0]["dataset_id"] == 7
    assert got[0]["provisional"] is False


def test_active_list_round_trip_through_leaf_matches_store():
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        db = _seeded_db(tmp)
        now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        leaf_got = ack_matcher_exports.active_warning_acknowledgements(
            db, 7, 3, now=now
        )
        store_got = store.active_warning_acknowledgements(
            db, 7, 3, now=now
        )
    assert leaf_got == store_got


def test_empty_matcher_round_trip_through_store():
    matcher = store.warning_acknowledgement_matcher([])
    assert callable(matcher)
    assert matcher("col", "rule", "val", None, None) is False


def test_facade_patch_does_not_rebind_leaf_or_canonical(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(acks, "_ack_status", sentinel)
    assert acks._ack_status is sentinel
    assert ack_matcher_exports._ack_status is ack_active._ack_status
    assert store._ack_status is ack_active._ack_status


def test_leaf_patch_does_not_rebind_facades(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(ack_matcher_exports, "_ack_status", sentinel)
    assert ack_matcher_exports._ack_status is sentinel
    assert acks._ack_status is ack_active._ack_status
    assert store._ack_status is ack_active._ack_status
