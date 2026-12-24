"""Pins for the carry-clear salt split (track RO).

The salt body moved from support_inbox_core.py into the
support_inbox_salt.py leaf; support_inbox_core keeps a
thin wrapper under the original name so the public
name's module home stays on support_inbox_core (the
track RM residency pin). These pins hold the identity
chain, the module homes, the leaf isolation, the pickle
paths, and the salt round trip.
"""

import pickle
import re
import subprocess
import sys

from flask import Flask, session

import support_admin_list
import support_inbox
import support_inbox_core
import support_inbox_salt
import support_routes


def _app():
    app = Flask(__name__)
    app.secret_key = "ro-pin"
    return app


def test_leaf_module_home():
    assert support_inbox_salt._carry_clear_salt.__module__ == \
        "support_inbox_salt"


def test_core_wrapper_module_home():
    assert support_inbox_core._carry_clear_salt.__module__ == \
        "support_inbox_core"


def test_identity_chain():
    assert support_inbox._carry_clear_salt is \
        support_inbox_core._carry_clear_salt
    assert support_admin_list._carry_clear_salt is \
        support_inbox_core._carry_clear_salt
    assert support_routes._carry_clear_salt is \
        support_inbox_core._carry_clear_salt


def test_leaf_isolation_subprocess():
    code = (
        "import support_inbox_salt, sys\n"
        "assert 'support_inbox_core' not in sys.modules\n"
        "assert 'support_inbox' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        support_inbox_salt._carry_clear_salt, protocol=2)
    assert pickle.loads(blob) is \
        support_inbox_salt._carry_clear_salt


def test_old_path_pickle_resolves_to_wrapper():
    blob = (b"\x80\x02csupport_inbox_core\n"
            b"_carry_clear_salt\n.")
    assert pickle.loads(blob) is \
        support_inbox_core._carry_clear_salt


def test_mint_format_and_stability():
    app = _app()
    with app.test_request_context():
        salt = support_inbox_core._carry_clear_salt()
        assert re.fullmatch(r"[0-9a-f]{32}", salt)
        assert session["carry_clear_salt"] == salt
        assert support_inbox_core._carry_clear_salt() == salt


def test_leaf_and_wrapper_agree():
    app = _app()
    with app.test_request_context():
        assert support_inbox_salt._carry_clear_salt() == \
            support_inbox_core._carry_clear_salt()


def test_valid_existing_salt_kept():
    app = _app()
    with app.test_request_context():
        session["carry_clear_salt"] = "0" * 32
        assert support_inbox_core._carry_clear_salt() == "0" * 32


def test_invalid_salt_replaced():
    app = _app()
    with app.test_request_context():
        session["carry_clear_salt"] = "bogus"
        salt = support_inbox_core._carry_clear_salt()
        assert salt != "bogus"
        assert re.fullmatch(r"[0-9a-f]{32}", salt)
        assert session["carry_clear_salt"] == salt


def test_non_string_salt_replaced():
    app = _app()
    with app.test_request_context():
        session["carry_clear_salt"] = 12345
        salt = support_inbox_core._carry_clear_salt()
        assert re.fullmatch(r"[0-9a-f]{32}", salt)


def test_fresh_session_mints_fresh_salt():
    app = _app()
    with app.test_request_context():
        first = support_inbox_core._carry_clear_salt()
    with app.test_request_context():
        second = support_inbox_core._carry_clear_salt()
    assert first != second


def test_leaf_patch_does_not_reach_wrapper(monkeypatch):
    app = _app()
    monkeypatch.setattr(
        support_inbox_salt, "_carry_clear_salt",
        lambda: "f" * 32)
    with app.test_request_context():
        salt = support_inbox_core._carry_clear_salt()
        assert re.fullmatch(r"[0-9a-f]{32}", salt)
        assert salt != "f" * 32
