"""Track KJ: mail config/address helper extraction pins."""

import subprocess
import sys

import mail_config
import mailer

MOVED = [
    "_EMAIL_RE",
    "_recipient_domain",
    "configured_origin",
    "is_enabled",
    "normalize_email",
    "transport_name",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(mailer, name) is getattr(mail_config, name), name


def test_leaf_imports_without_mailer():
    code = (
        "import sys; import mail_config; "
        "assert 'mailer' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_normalize_and_domain_round_trip():
    assert mail_config.normalize_email("") == (None, None)
    assert mail_config.normalize_email("  Alice@Example.COM ") == (
        "alice@example.com", None)
    email, error = mail_config.normalize_email("not-an-address")
    assert email is None and error
    assert mail_config._recipient_domain("a@Example.com") == "example.com"
    assert mail_config._recipient_domain("junk") == "invalid"


def test_enabled_gate_round_trip(monkeypatch):
    for var in ("DATAWATCH_MAIL_TRANSPORT", "DATAWATCH_RESEND_API_KEY",
                "DATAWATCH_MAIL_FROM", "DATAWATCH_PUBLIC_ORIGIN",
                "DATAWATCH_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    # Dark by default: log transport, email not enabled.
    assert mail_config.transport_name() == "log"
    assert mail_config.configured_origin() == ""
    assert not mail_config.is_enabled()
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv("DATAWATCH_MAIL_FROM", "DataWatch <a@example.com>")
    # Still dark without a configured public origin.
    assert not mail_config.is_enabled()
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", "https://example.com/")
    assert mail_config.configured_origin() == "https://example.com"
    assert mail_config.is_enabled()
    # A non-HTTPS origin never enables email.
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", "http://example.com")
    assert mail_config.configured_origin() == ""
    assert not mail_config.is_enabled()
