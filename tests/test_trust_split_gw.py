"""Track GW pins: session/email helpers extracted from trust.py into
trust_helpers.py, re-exported identically so callers are unchanged.
"""

import subprocess
import sys

import trust
import trust_helpers

MOVED = (
    "SESSION_USER_KEYS",
    "_parse_bounded_int",
    "send_reset_email",
    "send_verification_email",
    "stamp_session",
    "validate_session",
)


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(trust, name) is getattr(trust_helpers, name)
    assert trust.SESSION_USER_KEYS == (
        "user_id", "username", "session_version",
        "user_created_at", "session_epoch",
    )


def test_leaf_imports_without_trust():
    code = (
        "import sys; import trust_helpers; "
        "assert 'trust' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_parse_bounded_int_round_trip():
    assert trust._parse_bounded_int(" 7 ", 1, 10) == 7
    assert trust._parse_bounded_int("0", 1, 10) is None
    assert trust._parse_bounded_int("11", 1, 10) is None
    assert trust._parse_bounded_int("nope", 1, 10) is None
    assert trust._parse_bounded_int(None, 1, 10) is None


def test_email_senders_noop_without_enabled_mail():
    # Email is not enabled by default, so both senders must refuse
    # rather than claim a send that did not happen.
    user = {"id": 1, "email": "pilot@example.com",
            "email_verified_at": None}
    assert trust.send_verification_email("unused.db", user) is False
    verified = dict(user, email_verified_at="2026-12-17T00:00:00Z")
    assert trust.send_reset_email("unused.db", verified) is False
    assert trust.send_verification_email("unused.db", None) is False
    assert trust.send_reset_email("unused.db", None) is False
