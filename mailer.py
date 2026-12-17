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

import datetime
import hashlib
import hmac
import json
import timeutil
import logging
import os
import queue
import re
import secrets
import sqlite3
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import dbconn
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

logger = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
SEND_TIMEOUT_SECONDS = 10
DEFAULT_DAILY_CAP = 100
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
_counters = {"sent": 0, "failed": 0, "dropped": 0, "capped": 0,
             "circuit_open": 0}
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


def daily_cap():
    """Hard daily send cap. Invalid values fall back to the free-tier
    default rather than to unlimited, so a typo cannot remove the
    spend stop."""
    raw = os.environ.get("DATAWATCH_MAIL_DAILY_CAP", "").strip()
    if not raw:
        return DEFAULT_DAILY_CAP
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_DAILY_CAP
    return max(0, min(value, 100000))


RECIPIENT_DAILY_CAP = 20


def _pools(kind):
    """(pool, pool cap) pairs one send counts against.

    Alert mail gets at most half the daily cap so an alert storm
    cannot lock out verification and reset mail. Every send also
    counts against the total cap.
    """
    cap = daily_cap()
    pools = [("total", cap)]
    if kind == "alert" and cap:
        pools.append(("alert", max(1, cap // 2)))
    return pools


def _persistent_reserve(pools, today, recipient=None):
    """Reserve in SQLite in the app database, so a restart or
    deploy cannot refill the daily budget. Returns True when
    reserved, False when capped, None when no database is
    configured or it cannot be used (caller falls back to the
    in-process counter, which still stops volume between
    restarts)."""
    db_path = _guard_db_path()
    if not db_path:
        return None
    try:

        conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mail_send_guard ("
                "day TEXT NOT NULL, pool TEXT NOT NULL, "
                "attempts INTEGER NOT NULL, "
                "PRIMARY KEY (day, pool))")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS "
                "mail_recipient_guard ("
                "day TEXT NOT NULL, recipient TEXT NOT NULL, "
                "attempts INTEGER NOT NULL, "
                "PRIMARY KEY (day, recipient))")
            for pool, cap in pools:
                row = conn.execute(
                    "SELECT attempts FROM mail_send_guard "
                    "WHERE day = ? AND pool = ?",
                    (today.isoformat(), pool)).fetchone()
                if (row[0] if row else 0) >= cap:
                    conn.rollback()
                    return False
            if recipient:
                row = conn.execute(
                    "SELECT attempts FROM mail_recipient_guard "
                    "WHERE day = ? AND recipient = ?",
                    (today.isoformat(), recipient)).fetchone()
                if (row[0] if row else 0) >= RECIPIENT_DAILY_CAP:
                    conn.rollback()
                    return False
            for pool, _cap in pools:
                conn.execute(
                    "INSERT INTO mail_send_guard (day, pool, attempts) "
                    "VALUES (?, ?, 1) ON CONFLICT(day, pool) "
                    "DO UPDATE SET attempts = attempts + 1",
                    (today.isoformat(), pool))
            if recipient:
                conn.execute(
                    "INSERT INTO mail_recipient_guard "
                    "(day, recipient, attempts) "
                    "VALUES (?, ?, 1) "
                    "ON CONFLICT(day, recipient) "
                    "DO UPDATE SET attempts = attempts + 1",
                    (today.isoformat(), recipient))
            cutoff = (
                today - datetime.timedelta(days=7)).isoformat()
            conn.execute(
                "DELETE FROM mail_send_guard WHERE day < ?",
                (cutoff,))
            conn.execute(
                "DELETE FROM mail_recipient_guard WHERE day < ?",
                (cutoff,))
            conn.commit()
            return True
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=mail_guard_persist_failed error_type=%s",
            type(exc).__name__)
        return None


def _guard_blocked(kind="mail"):
    """Reason sending is stopped right now, or None. Peek only: the
    attempt is reserved in send_now, so queued mail counts when a
    worker actually sends it."""
    if _circuit_blocked():
        return "circuit_open"
    with _guard_lock:
        today = timeutil.utc_now().date()
        if _guard["day"] == today:
            for pool, cap in _pools(kind):
                if _guard["pools"].get(pool, 0) >= cap:
                    return "capped"
    return None


def _reserve_send(to, kind):
    """Reserve one send. Returns (stop reason or None,
    probe claim or None). The probe claim is taken
    before the cap reserve and handed back if a cap
    stops this send, so a capped probe does not wedge
    the breaker until the claim expires (track CP)."""
    import hashlib

    recipient = hashlib.sha256(
        (to or "").strip().casefold().encode("utf-8")).hexdigest()[:16]
    # Cap peek before claiming the probe (track CP
    # review): a send already over the daily cap must
    # not claim and hand back the probe on every
    # attempt. The reserve below stays authoritative.
    with _guard_lock:
        today_peek = timeutil.utc_now().date()
        if _guard["day"] == today_peek:
            if _guard["recipients"].get(
                    recipient, 0) >= RECIPIENT_DAILY_CAP:
                return ("capped", None)
            for pool, cap in _pools(kind):
                if _guard["pools"].get(pool, 0) >= cap:
                    return ("capped", None)
        elif any(cap <= 0 for _pool, cap in _pools(kind)):
            return ("capped", None)
    blocked, probe_claim = _circuit_admit()
    if blocked:
        return (blocked, None)
    with _guard_lock:
        today = timeutil.utc_now().date()
        if _guard["day"] != today:
            _guard["day"] = today
            _guard["pools"] = {}
            _guard["recipients"] = {}
        pools = _pools(kind)
        persisted = _persistent_reserve(pools, today, recipient)
        capped = persisted is False
        if persisted is None:
            if _guard["recipients"].get(
                    recipient, 0) >= RECIPIENT_DAILY_CAP:
                capped = True
            for pool, cap in pools:
                if _guard["pools"].get(pool, 0) >= cap:
                    capped = True
        if not capped:
            for pool, _cap in pools:
                _guard["pools"][pool] = _guard["pools"].get(pool, 0) + 1
            _guard["recipients"][recipient] = (
                _guard["recipients"].get(recipient, 0) + 1)
    if capped:
        _release_probe(probe_claim)
        return ("capped", None)
    return (None, probe_claim)


def usage():
    """(attempts today, daily cap) for the ops page warning.

    Reads the persisted total when the app database is known, so
    the warning stays truthful across a restart.
    """
    today = timeutil.utc_now().date()
    db_path = _guard_db_path()
    if db_path:
        try:

            conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
            try:
                row = conn.execute(
                    "SELECT attempts FROM mail_send_guard "
                    "WHERE day = ? AND pool = 'total'",
                    (today.isoformat(),)).fetchone()
                return (row[0] if row else 0), daily_cap()
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    with _guard_lock:
        attempts = (
            _guard["pools"].get("total", 0)
            if _guard["day"] == today else 0)
        return attempts, daily_cap()


def pool_usage():
    """Today's mail cap usage split by pool, for the ops page.

    Returns {"alert": (used, cap), "other": (used, cap)}.
    Alert mail is capped at half the daily cap; other mail
    (verification, reset) counts against the full daily cap,
    so its used count is the total minus alert sends and its
    cap is the daily cap. Reads persisted counts when the
    app database is known, like usage().
    """
    cap = daily_cap()
    alert_cap = max(1, cap // 2) if cap else 0
    today = timeutil.utc_now().date()
    counts = None
    db_path = _guard_db_path()
    if db_path:
        try:

            conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
            try:
                rows = conn.execute(
                    "SELECT pool, attempts FROM mail_send_guard "
                    "WHERE day = ?",
                    (today.isoformat(),)).fetchall()
                counts = dict(rows)
            finally:
                conn.close()
        except sqlite3.Error:
            counts = None
    if counts is None:
        with _guard_lock:
            counts = (
                dict(_guard["pools"])
                if _guard["day"] == today else {})
    alert_used = counts.get("alert", 0)
    total_used = counts.get("total", 0)
    return {
        "alert": (alert_used, alert_cap),
        "other": (max(0, total_used - alert_used), cap),
    }


def _reset_send_guards():
    """Test hook: clear cap and circuit state between cases."""
    with _guard_lock:
        _guard.update(day=None, pools={}, recipients={},
                      consecutive_failures=0, open_until=0.0,
                      last_failure_at=0.0, probe_until=0.0)
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS mail_send_guard ("
                    "day TEXT NOT NULL, pool TEXT NOT NULL, "
                    "attempts INTEGER NOT NULL, "
                    "PRIMARY KEY (day, pool))")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS "
                    "mail_recipient_guard ("
                    "day TEXT NOT NULL, recipient TEXT NOT NULL, "
                    "attempts INTEGER NOT NULL, "
                    "PRIMARY KEY (day, recipient))")
                conn.execute("DELETE FROM mail_circuit")
                conn.execute(
                    "DELETE FROM mail_send_guard")
                conn.execute(
                    "DELETE FROM mail_recipient_guard")
                conn.commit()
            finally:
                conn.close()
    except sqlite3.Error:
        pass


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
