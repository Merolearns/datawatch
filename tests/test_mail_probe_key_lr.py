"""Track LR pins: probe idempotency keys in a leaf module.

The probe idempotency salt and key derivation moved verbatim
from mailer.py into mail_probe_key.py. mailer re-exports both
names identically, so send_now and existing callers keep the
same objects. mail_probe_key is canonical for patching these
names.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import mail_probe_key
import mailer

MOVED_NAMES = ["_EPHEMERAL_IDEMPOTENCY_SALT", "_probe_idempotency_key"]

ARGS = ("123.5", "alert", "X@Y.example", "s", "t")


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 2
    for name in MOVED_NAMES:
        assert getattr(mailer, name) is getattr(mail_probe_key, name), name


def test_leaf_does_not_import_mailer():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import mail_probe_key; "
        "assert 'mailer' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_probe_key_round_trip(monkeypatch):
    monkeypatch.setenv("DATAWATCH_SECRET", "secret-one")
    first = mail_probe_key._probe_idempotency_key(*ARGS)
    # Same incident and same mail reuse the key.
    assert mailer._probe_idempotency_key(*ARGS) == first
    assert first.startswith("datawatch-probe-")
    # No address leaves in the key.
    assert "x@y.example" not in first
    # A different secret changes the key.
    monkeypatch.setenv("DATAWATCH_SECRET", "secret-two")
    assert mail_probe_key._probe_idempotency_key(*ARGS) != first
    # A later incident with identical mail gets a fresh key.
    monkeypatch.setenv("DATAWATCH_SECRET", "secret-one")
    later = mail_probe_key._probe_idempotency_key(
        "999.5", "alert", "X@Y.example", "s", "t")
    assert later != first
    # Without a configured secret the ephemeral salt still
    # keeps keys stable within the process.
    monkeypatch.delenv("DATAWATCH_SECRET")
    ephemeral = mail_probe_key._probe_idempotency_key(*ARGS)
    assert mail_probe_key._probe_idempotency_key(*ARGS) == ephemeral
    assert ephemeral != first


def test_moved_names_pickle_by_leaf_path():
    func = mail_probe_key._probe_idempotency_key
    assert pickle.loads(pickle.dumps(func)) is func
    salt = mail_probe_key._EPHEMERAL_IDEMPOTENCY_SALT
    assert pickle.loads(pickle.dumps(salt)) == salt
