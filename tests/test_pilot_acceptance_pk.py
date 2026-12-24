"""Track PK pins: beta acceptance core lives in
pilot_acceptance.py. The required marker and ip hash are
re-exported by pilot identically; recording, state, and
receipt stay as pilot wrappers passing pilot's current
terms globals into the leaf at call time."""

import pickle
import sqlite3
import subprocess
import sys

import pytest
from flask import Flask

import pilot
import pilot_acceptance

REEXPORTED = ("mark_beta_acceptance_required", "_ip_hash")
WRAPPED = ("record_beta_acceptance", "beta_acceptance_state",
           "beta_acceptance_receipt")
MOVED = REEXPORTED + WRAPPED


def test_reexport_identity():
    for name in REEXPORTED:
        assert getattr(pilot, name) is getattr(
            pilot_acceptance, name), name


def test_wrapper_module_home_and_leaf_distinct():
    for name in WRAPPED:
        wrapper = getattr(pilot, name)
        assert wrapper.__module__ == "pilot", name
        assert wrapper is not getattr(
            pilot_acceptance, name), name


def test_leaf_defines_no_terms_constants():
    # The leaf must not hold its own copy of the terms
    # constants; they arrive by injection from pilot.
    for name in ("BETA_TERMS_VERSION", "BETA_GATE_CUTOFF",
                 "GRANDFATHER_DEADLINE", "BETA_TERMS_ARCHIVE",
                 "BETA_TERMS_LEGACY_HASHES", "_terms_hash"):
        assert not hasattr(pilot_acceptance, name), name
    assert pilot_acceptance._connect is pilot._connect
    assert pilot_acceptance._now is pilot._now


def test_grandfather_deadline_unchanged():
    assert pilot.GRANDFATHER_DEADLINE == "2027-01-15"


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys; import pilot_acceptance; "
        "sys.exit(1 if 'pilot' in sys.modules else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, timeout=120)
    assert result.returncode == 0


def test_pickle_paths():
    for name in REEXPORTED:
        fn = getattr(pilot_acceptance, name)
        assert pickle.loads(pickle.dumps(fn)) is fn
    for name in WRAPPED:
        fn = getattr(pilot, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves():
    for name in MOVED:
        data = ("cpilot\n%s\n." % name).encode()
        assert pickle.loads(data) is getattr(pilot, name)


@pytest.fixture()
def db_path(tmp_path):
    path = str(tmp_path / "accept.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE beta_acceptance_required"
        " (user_id INTEGER, username TEXT, required_at TEXT)")
    conn.execute(
        "CREATE TABLE beta_acceptances"
        " (user_id INTEGER, username TEXT, version INTEGER,"
        " accepted_at TEXT, ip_hash TEXT, terms_hash TEXT,"
        " method TEXT, ua_hash TEXT)")
    conn.commit()
    conn.close()
    return path


def test_acceptance_round_trip(db_path):
    app = Flask(__name__)
    app.secret_key = "pk-pin-secret"
    with app.test_request_context(
            headers={"User-Agent": "pin-agent"}):
        state = pilot.beta_acceptance_state(
            db_path, 7, "owner", now="2026-06-01")
        assert state["accepted"] is False
        assert state["blocked"] is False
        pilot.mark_beta_acceptance_required(db_path, 7, "owner")
        state = pilot.beta_acceptance_state(
            db_path, 7, "owner", now="2026-06-01")
        assert state["required"] is True
        assert state["blocked"] is True
        ip_hash = pilot._ip_hash()
        assert len(ip_hash) == 64
        pilot.record_beta_acceptance(db_path, 7, ip_hash, "owner")
        state = pilot.beta_acceptance_state(
            db_path, 7, "owner", now="2026-06-01")
        assert state["accepted"] is True
        assert state["blocked"] is False
        assert state["version"] == pilot.BETA_TERMS_VERSION
        receipt = pilot.beta_acceptance_receipt(db_path, 7, "owner")
        assert receipt is not None
        assert receipt["version"] == pilot.BETA_TERMS_VERSION
        assert receipt["method"] == "accept_page"
        assert len(receipt["terms_hash_short"]) == 12
        assert receipt["accepted_date"] == \
            receipt["accepted_at"][:10]


def test_version_bump_patch_governs_state(db_path, monkeypatch):
    app = Flask(__name__)
    app.secret_key = "pk-pin-secret"
    with app.test_request_context():
        pilot.record_beta_acceptance(db_path, 5, "f" * 64, "owner")
    monkeypatch.setattr(
        pilot, "BETA_TERMS_VERSION", pilot.BETA_TERMS_VERSION + 1)
    state = pilot.beta_acceptance_state(
        db_path, 5, "owner", now="2026-06-01")
    assert state["accepted"] is False
    assert state["terms_changed"] is True


def test_leaf_direct_call_fails_closed(db_path):
    with pytest.raises(TypeError):
        pilot_acceptance.beta_acceptance_state(db_path, 7, "owner")
    with pytest.raises(TypeError):
        pilot_acceptance.record_beta_acceptance(
            db_path, 7, "f" * 64, "owner")
    conn = sqlite3.connect(db_path)
    count = conn.execute(
        "SELECT COUNT(*) FROM beta_acceptances").fetchone()[0]
    conn.close()
    assert count == 0


def test_username_binding_round_trip(db_path):
    pilot.mark_beta_acceptance_required(db_path, 9, "first")
    state = pilot.beta_acceptance_state(
        db_path, 9, "second", now="2026-06-01")
    assert state["required"] is False
    assert pilot.beta_acceptance_receipt(
        db_path, 9, "second") is None


def test_record_stores_hashed_ip_and_ua(db_path):
    app = Flask(__name__)
    app.secret_key = "pk-pin-secret"
    with app.test_request_context(
            headers={"User-Agent": "pin-agent"}):
        pilot.record_beta_acceptance(
            db_path, 3, "f" * 64, "owner", method="register_form")
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT ip_hash, ua_hash, method FROM beta_acceptances"
        " WHERE user_id = 3").fetchone()
    conn.close()
    assert row[0] == "f" * 64
    assert len(row[1]) == 64 and row[1] != "pin-agent"
    assert row[2] == "register_form"
