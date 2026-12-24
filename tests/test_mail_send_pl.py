"""Track PL pins: the mail send body lives in mail_send behind wrappers.

mailer.send_now and mailer._post_json remain as thin wrappers with
their original signatures and module homes, passing mailer's current
globals at call time, so the established patch seams keep governing.
The leaf fails closed without its injected collaborators and never
imports mailer.
"""

import inspect
import pickle
import subprocess
import sys

import pytest

import mail_caps
import mail_circuit
import mail_config
import mail_probe_key
import mail_send
import mailer


@pytest.fixture(autouse=True)
def _clean_guards():
    mailer._reset_send_guards()
    yield
    mailer._reset_send_guards()


def _resend_env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "pl-test-key")
    monkeypatch.setenv("DATAWATCH_MAIL_FROM", "DataWatch <alerts@example.com>")


def test_module_homes_and_wrapper_identity():
    assert mailer.send_now.__module__ == "mailer"
    assert mailer._post_json.__module__ == "mailer"
    assert mail_send.send_now.__module__ == "mail_send"
    assert mail_send.post_json.__module__ == "mail_send"
    assert mailer.send_now is not mail_send.send_now
    assert mailer._post_json is not mail_send.post_json


def test_signatures_preserved():
    params = list(inspect.signature(mailer.send_now).parameters.values())
    assert [p.name for p in params] == ["to", "subject", "text", "kind"]
    assert params[3].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[3].default == "mail"
    params = list(inspect.signature(mailer._post_json).parameters.values())
    assert [p.name for p in params] == ["url", "payload", "headers", "timeout"]


def test_constants_stay_on_mailer():
    assert mailer.RESEND_ENDPOINT == "https://api.resend.com/emails"
    assert mailer.SEND_TIMEOUT_SECONDS == 10
    assert mailer.logger.name == "mailer"


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys; import mail_send; "
        "assert 'mailer' not in sys.modules, 'leaf imported mailer'; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_paths():
    assert pickle.loads(pickle.dumps(mail_send.send_now)) is mail_send.send_now
    assert pickle.loads(pickle.dumps(mail_send.post_json)) is mail_send.post_json
    assert pickle.loads(pickle.dumps(mailer.send_now)) is mailer.send_now
    assert pickle.loads(pickle.dumps(mailer._post_json)) is mailer._post_json


def test_leaf_fails_closed_without_collaborators():
    with pytest.raises(TypeError):
        mail_send.send_now("person@example.com", "Subject", "Body")


def test_log_transport_round_trip(monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "log")
    assert mailer.send_now("person@example.com", "Subject", "Body") is False


def test_resend_round_trip_through_mailer_seam(monkeypatch):
    _resend_env(monkeypatch)
    seen = {}

    def fake_post(url, payload, headers, timeout):
        seen.update(url=url, payload=payload, headers=headers,
                    timeout=timeout)
        return 200

    monkeypatch.setattr(mailer, "_post_json", fake_post)
    before = mailer.counters().get("sent", 0)
    assert mailer.send_now(
        "person@example.com", "Hello\nBcc: victim@example.com", "Body",
    ) is True
    assert seen["url"] == mailer.RESEND_ENDPOINT
    assert seen["timeout"] == mailer.SEND_TIMEOUT_SECONDS
    assert seen["payload"]["to"] == ["person@example.com"]
    assert "\n" not in seen["payload"]["subject"]
    assert seen["headers"]["Authorization"].startswith("Bearer ")
    assert "Idempotency-Key" not in seen["headers"]
    assert mailer.counters().get("sent", 0) == before + 1


def test_mailer_post_json_patch_governs_failure(monkeypatch):
    _resend_env(monkeypatch)
    monkeypatch.setattr(mailer, "_post_json", lambda *a, **k: 500)
    before = mailer.counters().get("failed", 0)
    assert mailer.send_now("person@example.com", "Subject", "Body") is False
    assert mailer.counters().get("failed", 0) == before + 1


def test_leaf_post_json_intercepts_wrapper(monkeypatch):
    monkeypatch.setattr(
        mail_send, "post_json", lambda url, payload, headers, timeout: 299)
    assert mailer._post_json("https://example.invalid/x", {}, {}, 3) == 299


def test_leaf_direct_round_trip_with_real_collaborators(monkeypatch):
    _resend_env(monkeypatch)
    result = mail_send.send_now(
        "person@example.com", "Subject", "Body",
        transport_name=mail_config.transport_name,
        _recipient_domain=mail_config._recipient_domain,
        _count=mail_caps._count,
        _reserve_send=mail_caps._reserve_send,
        _record_outcome=mail_circuit._record_outcome,
        _probe_idempotency_key=mail_probe_key._probe_idempotency_key,
        _post_json=lambda *a, **k: 200,
        RESEND_ENDPOINT=mailer.RESEND_ENDPOINT,
        SEND_TIMEOUT_SECONDS=mailer.SEND_TIMEOUT_SECONDS,
        logger=mailer.logger)
    assert result is True


def test_leaf_loads_no_globals_beyond_stdlib_and_builtins():
    import dis

    def loaded(fn):
        return {i.argval for i in dis.get_instructions(fn)
                if i.opname == "LOAD_GLOBAL"}

    assert loaded(mail_send.send_now) == {
        "Exception", "len", "os", "repr", "type"}
    assert loaded(mail_send.post_json) == {"json", "urllib"}


def test_old_path_pickles_resolve_to_wrappers():
    assert pickle.loads(b"cmailer\nsend_now\n.") is mailer.send_now
    assert pickle.loads(b"cmailer\n_post_json\n.") is mailer._post_json


def test_transport_name_patch_on_mailer_governs(monkeypatch):
    _resend_env(monkeypatch)
    monkeypatch.setattr(mailer, "transport_name", lambda: "log")

    def forbidden(*a, **k):
        raise AssertionError("poster must not be called")

    monkeypatch.setattr(mailer, "_post_json", forbidden)
    assert mailer.send_now("person@example.com", "Subject", "Body") is False


def test_endpoint_and_timeout_patch_on_mailer_governs(monkeypatch):
    _resend_env(monkeypatch)
    monkeypatch.setattr(
        mailer, "RESEND_ENDPOINT", "https://example.invalid/pl-endpoint")
    monkeypatch.setattr(mailer, "SEND_TIMEOUT_SECONDS", 3)
    seen = {}

    def fake_post(url, payload, headers, timeout):
        seen.update(url=url, timeout=timeout)
        return 200

    monkeypatch.setattr(mailer, "_post_json", fake_post)
    assert mailer.send_now("person@example.com", "Subject", "Body") is True
    assert seen == {"url": "https://example.invalid/pl-endpoint",
                    "timeout": 3}


def test_recipient_domain_patch_and_logger_name(monkeypatch, caplog):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "log")
    monkeypatch.setattr(
        mailer, "_recipient_domain", lambda address: "sentinel.invalid")
    with caplog.at_level("INFO", logger="mailer"):
        assert mailer.send_now("person@example.com", "Subject", "Body") is False
    records = [r for r in caplog.records if r.name == "mailer"]
    assert records and "sentinel.invalid" in records[0].getMessage()
