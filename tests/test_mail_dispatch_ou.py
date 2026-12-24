"""Track OU pins: the mail dispatch queue and worker pool moved from
mailer.py into the mail_dispatch leaf, with mailer.dispatch as a
wrapper that injects mailer's current globals at call time."""

import pickle
import subprocess
import sys
import threading
from pathlib import Path

import mail_dispatch
import mailer

ROOT = Path(__file__).resolve().parent.parent


def test_queue_state_identity():
    assert mailer._queue is mail_dispatch._queue
    assert mailer._workers is mail_dispatch._workers
    assert mailer._workers_lock is mail_dispatch._workers_lock
    assert mailer._worker is mail_dispatch._worker


def test_logger_identity_and_name():
    # The leaf logs under the "mailer" name on purpose, so it resolves
    # to the very same logger object as mailer.logger.
    assert mail_dispatch.logger is mailer.logger
    assert mail_dispatch.logger.name == "mailer"


def test_leaf_isolation():
    code = (
        "import sys; import mail_dispatch; "
        "assert 'mailer' not in sys.modules, 'leaf pulled in mailer'; "
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_pickle_paths():
    assert b"mail_dispatch" in pickle.dumps(mail_dispatch.dispatch)
    assert b"mail_dispatch" in pickle.dumps(mail_dispatch._worker)
    # The public wrapper still pickles under its mailer home.
    assert pickle.loads(pickle.dumps(mailer.dispatch)) is mailer.dispatch
    # Hand-built old-path pickles resolve through the re-export.
    assert pickle.loads(b"cmailer\n_worker\n.") is mail_dispatch._worker
    assert pickle.loads(b"cmailer\ndispatch\n.") is mailer.dispatch


def test_sync_dispatch_uses_patched_send_now(monkeypatch):
    calls = []

    def fake_send_now(to, subject, text, *, kind="mail"):
        calls.append((to, subject, text, kind))
        return True

    monkeypatch.setattr(mailer, "send_now", fake_send_now)
    monkeypatch.setenv("DATAWATCH_MAIL_SYNC", "1")
    assert mailer.dispatch("a@b.example", "Hi", "body", kind="alert") is True
    assert calls == [("a@b.example", "Hi", "body", "alert")]


def test_sync_dispatch_log_transport_never_delivers(monkeypatch):
    monkeypatch.delenv("DATAWATCH_MAIL_TRANSPORT", raising=False)
    monkeypatch.setenv("DATAWATCH_MAIL_SYNC", "1")
    assert mailer.dispatch("a@b.example", "Hi", "body") is False


def test_guard_blocked_drop_via_mailer_seam(monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.delenv("DATAWATCH_MAIL_SYNC", raising=False)
    monkeypatch.setattr(mailer, "_guard_blocked", lambda kind: "dropped")
    assert mailer.dispatch("a@b.example", "Hi", "body") is False


def test_queued_round_trip_resolves_send_now_at_call_time(monkeypatch):
    calls = []
    done = threading.Event()

    def fake_send_now(to, subject, text, *, kind="mail"):
        calls.append((to, subject, text, kind))
        done.set()
        return True

    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.delenv("DATAWATCH_MAIL_SYNC", raising=False)
    monkeypatch.setattr(mailer, "_guard_blocked", lambda kind: None)
    monkeypatch.setattr(mailer, "send_now", fake_send_now)
    assert mailer.dispatch("a@b.example", "Hi", "body", kind="alert") is True
    assert done.wait(timeout=10), "queued mail was not delivered"
    mail_dispatch._queue.join()
    assert calls == [("a@b.example", "Hi", "body", "alert")]


def test_leaf_dispatch_patch_does_not_move_mailer_dispatch(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("leaf patch leaked into mailer.dispatch")

    monkeypatch.setattr(mail_dispatch, "dispatch", boom)
    monkeypatch.delenv("DATAWATCH_MAIL_TRANSPORT", raising=False)
    monkeypatch.setenv("DATAWATCH_MAIL_SYNC", "1")
    # mailer.dispatch is the wrapper bound at import time; the send
    # seam for behavior is mailer.send_now, not the leaf attribute.
    assert mailer.dispatch("a@b.example", "Hi", "body") is False
