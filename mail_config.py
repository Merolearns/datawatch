"""Mail configuration and address helpers (track KJ).

Extracted verbatim from mailer.py: address normalization, transport
selection, configured public origin, the enabled check, and the
recipient-domain helper used for log lines. Email stays dark until
a real transport, API key, sender, and public origin are all
configured; is_enabled() is the single gate routes check before
offering verification, reset, or email alerts, and user-facing
copy must keep saying email is not enabled while it returns False.

Patch target: patch the namespace where the caller looks the
name up. Leaf-internal calls resolve here (is_enabled reads
transport_name and configured_origin in mail_config), while
mailer.send_now and dispatch resolve transport_name and
_recipient_domain in mailer, and external callers look up
mailer.<name> at call time. Rebinding one namespace does not
affect the other.
"""

import os
import re
from urllib.parse import urlsplit


_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def normalize_email(raw):
    """(normalized email or None, error or None) for an optional address.

    Blank input is (None, None): email stays optional. The stored form
    is stripped and casefolded so one address maps to one account.
    Display-name forms, multiple addresses, and header-injection
    characters are rejected by the pattern.
    """
    value = (raw or "").strip()
    if not value:
        return None, None
    if len(value) > 254 or not _EMAIL_RE.fullmatch(value):
        return None, "Enter a valid email address, or leave it blank."
    local, _, domain = value.partition("@")
    if len(local) > 64 or ".." in value:
        return None, "Enter a valid email address, or leave it blank."
    return value.casefold(), None


def transport_name():
    name = os.environ.get("DATAWATCH_MAIL_TRANSPORT", "log").strip().lower()
    return name if name in ("log", "resend") else "log"


def configured_origin():
    """Configured public HTTPS origin for links in email, or "".

    Only DATAWATCH_PUBLIC_ORIGIN / DATAWATCH_BASE_URL count. Request
    headers are never consulted here.
    """
    for var in ("DATAWATCH_PUBLIC_ORIGIN", "DATAWATCH_BASE_URL"):
        value = os.environ.get(var, "").strip().rstrip("/")
        if not value:
            continue
        try:
            parts = urlsplit(value)
            if (
                parts.scheme == "https"
                and parts.hostname
                and parts.username is None
                and parts.password is None
                and not (parts.path or parts.query or parts.fragment)
                and not any(char.isspace() or ord(char) < 32 for char in value)
                and "\\" not in parts.netloc
                and (parts.port is None or parts.port > 0)
            ):
                return value
        except ValueError:
            continue
    return ""


def is_enabled():
    """True only when a real transport and link origin are configured."""
    return (
        transport_name() == "resend"
        and bool(os.environ.get("DATAWATCH_RESEND_API_KEY", "").strip())
        and bool(os.environ.get("DATAWATCH_MAIL_FROM", "").strip())
        and bool(configured_origin())
    )


def _recipient_domain(address):
    domain = (address or "").rpartition("@")[2].strip().lower()
    return domain if _EMAIL_RE.fullmatch("x@" + domain) else "invalid"

