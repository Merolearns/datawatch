"""Track HO: ack status and active set extracted to ack_active."""

import subprocess
import sys
from pathlib import Path

import ack_active
import ack_matcher
import acks
import store

NAMES = [
    "_ack_status", "_ack_is_active",
    "active_warning_acknowledgements",
]


def test_identity_across_modules():
    assert len(NAMES) == 3
    for name in NAMES:
        assert getattr(ack_matcher, name) is getattr(
            ack_active, name), name
        assert getattr(acks, name) is getattr(
            ack_active, name), name
        assert getattr(store, name) is getattr(
            ack_active, name), name


def test_leaf_imports_without_matcher():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_active; "
        "assert 'ack_matcher' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_status_round_trip():
    base = {"revoked_at": None, "consumed_at": None,
            "contract_version_id": 3, "expires_at": None}
    now = "2026-01-01T00:00:00+00:00"
    assert ack_active._ack_status(base, 3, now) == "active"
    assert ack_active._ack_is_active(base, 3, now)
    assert not ack_active._ack_is_active(base, 4, now)
    assert ack_active._ack_status(
        {**base, "expires_at": now}, 3, now) == "expired"


def test_active_set_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    assert ack_active.active_warning_acknowledgements(
        db, 1, 1) == []
