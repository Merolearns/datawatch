"""Email plumbing behind a transport interface (track D).

Email sending needs a Resend account and a sending domain, which are
owner-gated and do not exist yet. Everything user-facing (verification,
password reset, email alerts) is built against this module so flipping
email on is configuration only:

    DATAWATCH_MAIL_TRANSPORT=resend
    DATAWATCH_RESEND_API_KEY=<key>          (read at send time, never stored)
    DATAWATCH_MAIL_FROM=DataWatch <alerts@example.com>
    DATAWATCH_PUBLIC_ORIGIN=https://example.com   (or DATAWATCH_BASE_URL)

The public origin is required before email counts as enabled, because
verification and reset links must never be built from the request Host
header (host-header poisoning would let an attacker point a victim's
reset link at their own site).

Default transport is "log": send attempts write one structured log line
with the recipient domain only, never the full address, subject, body,
or any token, and report not delivered. User-facing copy must not claim
email works while the log transport is active; routes check
is_enabled() before offering verification, reset, or email alerts.

Sending is best effort and never raises into a user action. dispatch()
queues onto a bounded worker pool (like webhook delivery in monitor.py);
DATAWATCH_MAIL_SYNC=1 delivers inline, which tests use. Queued mail is
lost on restart. Failures are counted and logged by kind and status or
error type only.
"""

import json
import logging
import os
import queue
import re
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
SEND_TIMEOUT_SECONDS = 10

_queue = queue.Queue(maxsize=100)
_workers = []
_workers_lock = threading.Lock()
_counters = {"sent": 0, "failed": 0, "dropped": 0}
_counters_lock = threading.Lock()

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


def counters():
    with _counters_lock:
        return dict(_counters)


def _count(name):
    with _counters_lock:
        _counters[name] += 1
        return _counters[name]


def _recipient_domain(address):
    domain = (address or "").rpartition("@")[2].strip().lower()
    return domain if _EMAIL_RE.fullmatch("x@" + domain) else "invalid"


def _post_json(url, payload, headers, timeout):
    """POST JSON, return the HTTP status. Split out so tests can fake
    the HTTP layer without any network or account."""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(4096)
            return response.status
    except urllib.error.HTTPError as exc:
        # The error body can echo the recipient address; never read it
        # into logs. Status alone is enough to act on.
        return exc.code


def send_now(to, subject, text, *, kind="mail"):
    """Attempt one delivery. Returns True only if a real transport
    accepted it. Never raises; never logs the address, subject, body,
    token, or API key."""
    try:
        if transport_name() != "resend":
            logger.info(
                "event=mail_log_transport kind=%s recipient_domain=%s",
                kind,
                _recipient_domain(to),
            )
            return False
        # The key is read from the environment at send time and held
        # only for this call. It is never stored in the database, code,
        # or logs.
        api_key = os.environ.get("DATAWATCH_RESEND_API_KEY", "").strip()
        sender = os.environ.get("DATAWATCH_MAIL_FROM", "").strip()
        if not api_key or not sender:
            total = _count("failed")
            logger.warning(
                "event=mail_failed kind=%s reason=unconfigured failures_total=%s",
                kind,
                total,
            )
            return False
        # Subjects can carry user text (dataset names); a newline must
        # never reach a mail header, even through a JSON API.
        subject = " ".join(subject.splitlines())[:200]
        status = _post_json(
            RESEND_ENDPOINT,
            {"from": sender, "to": [to], "subject": subject, "text": text},
            {"Authorization": f"Bearer {api_key}"},
            timeout=SEND_TIMEOUT_SECONDS,
        )
        if 200 <= status < 300:
            _count("sent")
            logger.info(
                "event=mail_sent kind=%s recipient_domain=%s status=%s",
                kind,
                _recipient_domain(to),
                status,
            )
            return True
        total = _count("failed")
        logger.warning(
            "event=mail_failed kind=%s status=%s failures_total=%s",
            kind,
            status,
            total,
        )
        return False
    except Exception as exc:  # mail must never break a user action
        total = _count("failed")
        logger.warning(
            "event=mail_failed kind=%s error_type=%s failures_total=%s",
            kind,
            type(exc).__name__,
            total,
        )
        return False


def _worker():
    while True:
        to, subject, text, kind = _queue.get()
        try:
            send_now(to, subject, text, kind=kind)
        finally:
            _queue.task_done()


def dispatch(to, subject, text, *, kind="mail"):
    """Queue one email for best-effort delivery. Never raises.

    Returns True when queued (or delivered inline under
    DATAWATCH_MAIL_SYNC=1), False when dropped. Callers must not treat
    True as proof of delivery.
    """
    try:
        if os.environ.get("DATAWATCH_MAIL_SYNC") == "1":
            return send_now(to, subject, text, kind=kind)
        with _workers_lock:
            while len(_workers) < 2:
                worker = threading.Thread(target=_worker, daemon=True)
                worker.start()
                _workers.append(worker)
        _queue.put_nowait((to, subject, text, kind))
        return True
    except queue.Full:
        total = _count("dropped")
        logger.warning("event=mail_queue_full kind=%s dropped_total=%s", kind, total)
        return False
    except Exception as exc:
        total = _count("failed")
        logger.warning(
            "event=mail_dispatch_error kind=%s error_type=%s failures_total=%s",
            kind,
            type(exc).__name__,
            total,
        )
        return False
