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

Hidden-cost guard (track CF): a hard daily send cap stops mail before
it can run up a provider bill. The default matches the Resend free
tier daily allowance; DATAWATCH_MAIL_DAILY_CAP overrides it and 0
stops all sending. Five consecutive provider failures open a circuit
breaker for fifteen minutes so a broken key or provider outage is not
retried by every alert. Alert mail gets at most half the daily cap so
an alert storm cannot lock out verification and reset mail, and one
recipient gets at most twenty sends a day. The daily counts and
the circuit breaker persist in the app database (track CI): the
app registers its database path at startup, so no extra
environment variable is needed and a restart cannot refill the
budget or reopen the breaker early. DATAWATCH_DB still names the
database when the mailer runs without the app; with neither, the
guards are per process. Breaker failures decay (track CL): a
failure older than one hour stops counting toward the consecutive
threshold, and an operator can reset the breaker from the ops
page, audited, once the provider problem is fixed. After a
pause expires, one probe send proves the provider first
(track CP): other mail is dropped until it resolves, a
provider failure reopens the pause, and a permanent
recipient error releases the probe without reopening,
because the provider answered. Probe sends carry a
provider idempotency key (track CR) so a crash after
provider acceptance cannot duplicate the probe mail
within the provider dedupe window.
"""

import hashlib
import hmac
import json
import logging
import os
import queue
import re
import secrets
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from mail_circuit import (  # noqa: F401  (re-exported)
    CIRCUIT_DECAY_SECONDS,
    CIRCUIT_FAILURES,
    CIRCUIT_OPEN_SECONDS,
    CIRCUIT_PROBE_SECONDS,
    _circuit_admit,
    _circuit_blocked,
    _circuit_conn,
    _circuit_state_persisted,
    _claim_probe_persisted,
    _guard,
    _guard_db_path,
    _guard_lock,
    _record_outcome,
    _release_probe,
    circuit_state,
    reset_circuit,
    set_db_path,
)

from mail_caps import (  # noqa: F401  (re-exported)
    DEFAULT_DAILY_CAP,
    RECIPIENT_DAILY_CAP,
    _count,
    _counters,
    _counters_lock,
    _guard_blocked,
    _persistent_reserve,
    _pools,
    _reserve_send,
    _reset_send_guards,
    counters,
    daily_cap,
    pool_usage,
    usage,
)

logger = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
SEND_TIMEOUT_SECONDS = 10
# Salt for probe idempotency keys (track CY): the app
# secret when configured, so the key is stable across
# restarts and a crash retry reuses it; otherwise a
# per-process random salt, matching the ephemeral
# secret the app itself falls back to. Either way the
# key is an HMAC, so low-entropy mail content cannot
# be dictionary-attacked from a provider log.
_EPHEMERAL_IDEMPOTENCY_SALT = secrets.token_bytes(32)


def _probe_idempotency_key(incident, kind, to, subject,
                           text):
    """Provider idempotency key for one probe send.

    HMAC-SHA256 keyed with the app secret (domain
    separated), over the pause incident plus the mail
    content: same incident and same mail reuse the key
    so the provider dedupes a crash retry, a later
    incident gets a fresh key and really sends. No
    address or body leaves in the key, and without the
    secret the content cannot be guessed back from it.
    """
    secret = os.environ.get("DATAWATCH_SECRET", "")
    root = (secret.encode("utf-8") if secret
            else _EPHEMERAL_IDEMPOTENCY_SALT)
    # Dedicated subkey, so this purpose never shares
    # key material with sessions or tokens even though
    # it derives from the same configured secret.
    key = hmac.new(
        root, b"datawatch/mail-probe-idempotency/key/v1",
        hashlib.sha256).digest()
    # Length-prefixed fields: no boundary-shift
    # collision between recipient, subject, and body.
    fields = ("datawatch/mail-probe-idempotency/v1",
              incident, kind, to.strip().lower(),
              subject, text)
    message = b"".join(
        str(len(part.encode("utf-8"))).encode("ascii")
        + b":" + part.encode("utf-8")
        for part in fields)
    digest = hmac.new(key, message,
                      hashlib.sha256).hexdigest()
    return "datawatch-probe-" + digest[:48]

_queue = queue.Queue(maxsize=100)
_workers = []
_workers_lock = threading.Lock()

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
    probe_claim = None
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
        blocked, probe_claim = _reserve_send(to, kind)
        if blocked:
            total = _count(blocked)
            logger.warning(
                "event=mail_%s kind=%s total=%s", blocked, kind, total)
            return False
        # Subjects can carry user text (dataset names); a newline must
        # never reach a mail header, even through a JSON API.
        subject = " ".join(subject.splitlines())[:200]
        headers = {"Authorization": f"Bearer {api_key}"}
        if probe_claim is not None:
            # Duplicate guard (track CR): Resend honors
            # Idempotency-Key for 24 hours. The key is
            # scoped to this pause incident (its expiry
            # instant) plus the mail content, so a probe
            # that crashes after provider acceptance and
            # is retried as a new probe of the same mail
            # in the same incident reuses the key and
            # the provider returns the first result
            # instead of sending twice, while a later
            # incident with identical mail gets a fresh
            # key and really sends. The key is a
            # salted HMAC (track CY): no address or
            # body leaves in it, and the content cannot
            # be guessed back from provider logs.
            incident = (
                repr(probe_claim[3])
                if len(probe_claim) > 3 else "unknown")
            headers["Idempotency-Key"] = (
                _probe_idempotency_key(
                    incident, kind, to, subject, text))
        status = _post_json(
            RESEND_ENDPOINT,
            {"from": sender, "to": [to], "subject": subject, "text": text},
            headers,
            timeout=SEND_TIMEOUT_SECONDS,
        )
        if 200 <= status < 300:
            _record_outcome(True, probe_claim=probe_claim)
            _count("sent")
            logger.info(
                "event=mail_sent kind=%s recipient_domain=%s status=%s",
                kind,
                _recipient_domain(to),
                status,
            )
            return True
        # 401/403 (key or account), 429, and 5xx are
        # provider trouble and count toward the
        # breaker; other 4xx are permanent request or
        # recipient errors and must not pause all mail.
        _record_outcome(
            False,
            count_failure=status in (401, 403, 429)
            or status >= 500,
            probe_claim=probe_claim)
        total = _count("failed")
        logger.warning(
            "event=mail_failed kind=%s status=%s failures_total=%s",
            kind,
            status,
            total,
        )
        return False
    except Exception as exc:  # mail must never break a user action
        _record_outcome(False, probe_claim=probe_claim)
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
        if transport_name() == "resend":
            blocked = _guard_blocked(kind)
            if blocked:
                total = _count(blocked)
                logger.warning(
                    "event=mail_%s kind=%s total=%s",
                    blocked, kind, total)
                return False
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
    except Exception as exc:  # noqa: BLE001 - deliberate: mail must never break a user action
        total = _count("failed")
        logger.warning(
            "event=mail_dispatch_error kind=%s error_type=%s failures_total=%s",
            kind,
            type(exc).__name__,
            total,
        )
        return False
