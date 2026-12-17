"""Track FL: ack matcher extracted to ack_matcher."""

import subprocess
import sys
from pathlib import Path

import ack_matcher
import acks
import store

NAMES = [
    "_ack_status", "_ack_is_active",
    "active_warning_acknowledgements",
    "warning_acknowledgement_matcher",
]


def test_identity_across_acks_and_store():
    assert len(NAMES) == 4
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_matcher, name), name
        assert getattr(store, name) is getattr(ack_matcher, name), name


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_matcher; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_ack_status_matrix():
    base = {"revoked_at": None, "consumed_at": None,
            "contract_version_id": 3, "expires_at": None}
    now = "2026-01-01T00:00:00+00:00"
    assert ack_matcher._ack_status(base, 3, now) == "active"
    assert ack_matcher._ack_is_active(base, 3, now)
    assert ack_matcher._ack_status(
        {**base, "revoked_at": now}, 3, now) == "revoked"
    assert ack_matcher._ack_status(
        {**base, "consumed_at": now}, 3, now) == "used"
    assert ack_matcher._ack_status(base, 4, now) == "contract changed"
    assert ack_matcher._ack_status(
        {**base, "expires_at": now}, 3, now) == "expired"


def test_matcher_and_active_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    assert ack_matcher.active_warning_acknowledgements(
        db, 1, 1) == []
    ack_list = [
        {"id": 1, "column_name": "channel", "rule": "allowed",
         "value": "partner", "ceiling": 1, "observed_count": 1},
    ]
    matcher = acks.warning_acknowledgement_matcher(ack_list)
    assert matcher("channel", "allowed", "partner", row=1)
    assert not matcher("channel", "allowed", "partner", row=2)
    assert not matcher("channel", "allowed", "other", row=3)
    demoted, promoted = matcher.finalize()
    assert demoted == [] and promoted == []
