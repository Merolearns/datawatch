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
import logging
import os
import queue
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import dbconn

logger = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
SEND_TIMEOUT_SECONDS = 10
DEFAULT_DAILY_CAP = 100
CIRCUIT_FAILURES = 5
CIRCUIT_OPEN_SECONDS = 900
CIRCUIT_DECAY_SECONDS = 3600
# Half-open probe claim lifetime (track CP): a probe
# that never resolves releases after this long.
CIRCUIT_PROBE_SECONDS = 60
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
_guard_lock = threading.Lock()
_guard = {"day": None, "pools": {}, "recipients": {},
          "consecutive_failures": 0, "open_until": 0.0,
          "last_failure_at": 0.0, "probe_until": 0.0}
_db_path = None


def set_db_path(db_path):
    """Register the app database path (called by create_app).

    Mail cap and circuit state persist there by default, with no
    extra environment variable to forget in production.
    """
    global _db_path
    _db_path = str(db_path) if db_path else None


def _guard_db_path():
    path = _db_path or os.environ.get(
        "DATAWATCH_DB", "").strip() or None
    # An in-memory database is a fresh empty database per
    # connection, so persisted guards there would reset on
    # every check; treat it as unavailable.
    if path == ":memory:":
        return None
    return path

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


def _circuit_conn():

    db_path = _guard_db_path()
    if not db_path:
        return None
    conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mail_circuit ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "failures INTEGER NOT NULL DEFAULT 0, "
        "open_until REAL NOT NULL DEFAULT 0, "
        "last_failure_at REAL NOT NULL DEFAULT 0, "
        "probe_until REAL NOT NULL DEFAULT 0)")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(mail_circuit)")}
    if "last_failure_at" not in columns:
        # Pre-decay table (track CL). The existing row
        # gets 0, an unknown failure time, which decays
        # on the next failure instead of counting
        # forever.
        conn.execute(
            "ALTER TABLE mail_circuit ADD COLUMN "
            "last_failure_at REAL NOT NULL DEFAULT 0")
    if "probe_until" not in columns:
        # Pre-half-open table (track CP): no probe
        # claimed.
        conn.execute(
            "ALTER TABLE mail_circuit ADD COLUMN "
            "probe_until REAL NOT NULL DEFAULT 0")
    return conn


def _circuit_state_persisted():
    """(open_until, probe_until) from the database,
    (0, 0) when no row exists, None when unavailable."""
    try:
        conn = _circuit_conn()
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM mail_circuit WHERE id = 1").fetchone()
            conn.commit()
            if not row:
                return (0.0, 0.0)
            return (row[0] or 0.0, row[1] or 0.0)
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _claim_probe_persisted():
    """Atomically claim the half-open probe slot after a
    pause expires. Returns the claim expiry, or None
    when another send already holds the probe."""
    now = time.time()
    claim_until = now + CIRCUIT_PROBE_SECONDS
    try:
        conn = _circuit_conn()
        if conn is None:
            return None
        try:
            cur = conn.execute(
                "UPDATE mail_circuit SET probe_until = ? "
                "WHERE id = 1 AND open_until > 0 "
                "AND open_until <= ? AND probe_until <= ?",
                (claim_until, now, now))
            conn.commit()
            return claim_until if cur.rowcount else None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _release_probe(probe_claim):
    """Give back a probe claim this send took but did
    not use (cap stopped it, or a permanent recipient
    error proved the provider answered), exact-value
    so a successor claim is never cleared."""
    if not probe_claim:
        return
    if probe_claim[0] == "db":
        try:
            conn = _circuit_conn()
            if conn is not None:
                try:
                    conn.execute(
                        "UPDATE mail_circuit "
                        "SET probe_until = 0 WHERE id = 1 "
                        "AND probe_until = ?",
                        (probe_claim[1],))
                    conn.commit()
                finally:
                    conn.close()
        except sqlite3.Error:
            pass
    with _guard_lock:
        mirror = (probe_claim[2]
                  if len(probe_claim) > 2
                  else probe_claim[1])
        if _guard["probe_until"] == mirror:
            _guard["probe_until"] = 0.0


def _circuit_admit():
    """Reserve sending past the breaker. Returns
    (stop reason or None, probe claim or None); the
    claim binds the outcome to the breaker generation
    that admitted it, so a stale outcome cannot close
    or reopen a successor probe (track CP)."""
    now = time.monotonic()
    wall = time.time()
    state = _circuit_state_persisted()
    if state is not None:
        open_until, probe_until = state
        with _guard_lock:
            mirror_open = _guard["open_until"]
            mirror_probe = _guard["probe_until"]
            if open_until > wall:
                _guard["open_until"] = (
                    now + (open_until - wall))
            if probe_until > wall:
                _guard["probe_until"] = (
                    now + (probe_until - wall))
        if open_until > wall or (
                open_until == 0 and now < mirror_open):
            return ("circuit_open", None)
        if open_until > 0:
            if probe_until > wall or (
                    probe_until == 0
                    and now < mirror_probe):
                return ("circuit_open", None)
            claim = _claim_probe_persisted()
            if claim is None:
                return ("circuit_open", None)
            with _guard_lock:
                _guard["probe_until"] = (
                    now + CIRCUIT_PROBE_SECONDS)
                mirror = _guard["probe_until"]
            return (None, ("db", claim, mirror, open_until))
        if mirror_open > 0:
            # Expired pause exists only in the mirror
            # (database was down when it opened).
            if now < mirror_probe:
                return ("circuit_open", None)
            with _guard_lock:
                _guard["probe_until"] = (
                    now + CIRCUIT_PROBE_SECONDS)
                claim = _guard["probe_until"]
            return (None, ("mirror", claim, claim,
                           mirror_open))
        return (None, None)
    with _guard_lock:
        if now < _guard["open_until"]:
            return ("circuit_open", None)
        if _guard["open_until"] > 0:
            if now < _guard["probe_until"]:
                return ("circuit_open", None)
            _guard["probe_until"] = (
                now + CIRCUIT_PROBE_SECONDS)
            return (None, ("mirror", _guard["probe_until"],
                           _guard["probe_until"],
                           _guard["open_until"]))
    return (None, None)


def _circuit_blocked():
    """Peek for dispatch: True while paused or while a
    probe send is unresolved. An expired pause with no
    probe claimed does not block queueing; the worker
    claims the probe when it actually sends."""
    state = _circuit_state_persisted()
    wall = time.time()
    now = time.monotonic()
    if state is not None:
        open_until, probe_until = state
        if open_until > wall or probe_until > wall:
            return True
        if open_until > 0:
            with _guard_lock:
                return now < _guard["probe_until"]
    with _guard_lock:
        return (now < _guard["open_until"]
                or now < _guard["probe_until"])


def circuit_state():
    """Breaker state for the ops page (track CL).

    Returns {"open": bool, "resume": ISO UTC or None,
    "failures": int, "probe": bool,
    "probe_resume": ISO UTC or None}. Counts and times
    only, never
    recipients or provider details. Reads the persisted
    breaker first; the in-process mirror is the fallback
    when the database cannot be read.
    """
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                row = conn.execute(
                    "SELECT failures, open_until, "
                    "probe_until FROM mail_circuit "
                    "WHERE id = 1"
                ).fetchone()
                conn.commit()
            finally:
                conn.close()
            now = time.time()
            if row and row[1] > now:
                return {
                    "open": True,
                    "resume": datetime.datetime.fromtimestamp(
                        row[1],
                        datetime.timezone.utc).isoformat(),
                    "failures": row[0],
                    "probe": False, "probe_resume": None,
                }
            probe = bool(row and row[2] > now)
            return {
                "open": False, "resume": None,
                "failures": row[0] if row else 0,
                "probe": probe,
                "probe_resume": (
                    datetime.datetime.fromtimestamp(
                        row[2],
                        datetime.timezone.utc).isoformat()
                    if probe else None),
            }
    except sqlite3.Error:
        pass
    with _guard_lock:
        remaining = _guard["open_until"] - time.monotonic()
        probe_remaining = (
            _guard["probe_until"] - time.monotonic())
        failures = _guard["consecutive_failures"]
    if remaining > 0:
        return {
            "open": True,
            "resume": (
                datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(
                    seconds=remaining)).isoformat(),
            "failures": failures,
            "probe": False, "probe_resume": None,
        }
    probe = probe_remaining > 0
    return {
        "open": False, "resume": None,
        "failures": failures, "probe": probe,
        "probe_resume": (
            (datetime.datetime.now(datetime.timezone.utc)
             + datetime.timedelta(
                 seconds=probe_remaining)).isoformat()
            if probe else None),
    }


def reset_circuit(actor_user_id=None):
    """Operator reset of the mail breaker (track CL).

    Clears the persisted breaker and the in-process
    mirror so sending can resume once the provider
    problem is fixed, instead of waiting out the pause.
    The daily cap still stops volume, so a reset cannot
    run up a bill: failed attempts reserve cap allowance
    before the network call and are never refunded.
    Only an open breaker resets; a closed breaker's
    failure count decays on its own. Audited with the
    actor, whether the breaker was open, and the prior
    failure count and resume time, never any address
    or secret. Returns True when the breaker had been
    open.
    """
    state = circuit_state()
    # A running probe counts as open for reset: the
    # operator decision wins, and the late probe
    # outcome then belongs to a dead generation.
    was_open = state["open"] or state.get("probe")
    persisted = None
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if was_open:
                    # Only an open breaker resets. Clearing
                    # a closed breaker's failure count on
                    # demand would let repeated resets at
                    # four failures defeat the pause; the
                    # count decays on its own within the
                    # hour.
                    conn.execute(
                        "DELETE FROM mail_circuit "
                        "WHERE id = 1")
                # Same audit_log shape store.py writes;
                # the mailer owns its guard tables in the
                # app database, so the audit row lands in
                # the same transaction as the reset.
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS audit_log ("
                    "id INTEGER PRIMARY KEY, "
                    "actor_user_id INTEGER, "
                    "workspace_id INTEGER, "
                    "dataset_id INTEGER, "
                    "event_type TEXT NOT NULL, "
                    "summary TEXT NOT NULL, "
                    "metadata_json TEXT NOT NULL, "
                    "created_at TEXT NOT NULL)")
                conn.execute(
                    "INSERT INTO audit_log (actor_user_id, "
                    "workspace_id, dataset_id, event_type, "
                    "summary, metadata_json, created_at) "
                    "VALUES (?, NULL, NULL, "
                    "'mail_circuit_reset', "
                    "'Operator reset the mail circuit "
                    "breaker', ?, ?)",
                    (actor_user_id,
                     json.dumps(
                         {"was_open": was_open,
                          "failures_before":
                              state["failures"],
                          "resume_before": state["resume"]},
                         sort_keys=True),
                     datetime.datetime.now(
                         datetime.timezone.utc).isoformat()))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except (sqlite3.Error, TypeError, ValueError) as exc:  # json.dumps inside try
        persisted = False
        logger.warning(
            "event=mail_circuit_reset_failed error_type=%s",
            type(exc).__name__)
    if was_open and persisted is not False:
        # Clear the mirror only after the reset and its
        # audit row commit, or when no database is
        # configured and the mirror is the only state.
        # If the transaction failed, the persisted
        # breaker is authoritative and still blocks.
        with _guard_lock:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
    logger.info(
        "event=mail_circuit_reset was_open=%s persisted=%s",
        was_open, persisted)
    return was_open


def _guard_blocked(kind="mail"):
    """Reason sending is stopped right now, or None. Peek only: the
    attempt is reserved in send_now, so queued mail counts when a
    worker actually sends it."""
    if _circuit_blocked():
        return "circuit_open"
    with _guard_lock:
        today = datetime.datetime.now(datetime.timezone.utc).date()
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
        today_peek = datetime.datetime.now(
            datetime.timezone.utc).date()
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
        today = datetime.datetime.now(datetime.timezone.utc).date()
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


def _record_outcome(ok, count_failure=True, probe_claim=None):
    """Record a send outcome. Only provider failures count
    toward the breaker: a permanent recipient error (most
    4xx) must not pause all mail, and on a probe it
    releases the claim because the provider answered, so
    the next send probes again (track CP). A probe
    outcome closes or reopens only its own generation; a
    stale outcome cannot steal a successor probe."""
    if not ok and not count_failure:
        _release_probe(probe_claim)
        return
    opened = False
    persisted = False
    failures = None
    stale = False
    try:
        conn = _circuit_conn()
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                now = time.time()
                row = conn.execute(
                    "SELECT failures, last_failure_at, "
                    "open_until, probe_until "
                    "FROM mail_circuit WHERE id = 1"
                ).fetchone()
                claim_matches = bool(
                    probe_claim and row and (
                        (probe_claim[0] == "db"
                         and row[3] == probe_claim[1])
                        or (probe_claim[0] == "mirror"
                            and not row[3])))
                if ok:
                    stale = bool(
                        row and not claim_matches
                        and (row[2] > now
                             or (row[2] > 0
                                 and row[3] > now)))
                    if not stale:
                        conn.execute(
                            "DELETE FROM mail_circuit "
                            "WHERE id = 1")
                elif row and row[2] > now:
                    # Already paused: an in-flight send
                    # failing now must not extend the
                    # pause or count toward reopening.
                    conn.execute(
                        "UPDATE mail_circuit SET "
                        "last_failure_at = ? WHERE id = 1",
                        (now,))
                    failures = 0
                elif row and row[2] > 0 and not claim_matches:
                    # Stale failure from an earlier
                    # generation: a successor probe owns
                    # the breaker now.
                    stale = True
                elif row and row[2] > 0:
                    # Probe failed: reopen a full pause
                    # instead of counting one failure and
                    # letting the next send straight
                    # through.
                    conn.execute(
                        "UPDATE mail_circuit SET "
                        "failures = 0, open_until = ?, "
                        "probe_until = 0, "
                        "last_failure_at = ? WHERE id = 1",
                        (now + CIRCUIT_OPEN_SECONDS, now))
                    opened = True
                else:
                    # Decay (track CL): only failures
                    # inside the last hour count as
                    # consecutive.
                    if row and row[1] and \
                            now - row[1] <= \
                            CIRCUIT_DECAY_SECONDS:
                        failures = row[0] + 1
                    else:
                        failures = 1
                    if failures >= CIRCUIT_FAILURES:
                        conn.execute(
                            "INSERT INTO mail_circuit "
                            "(id, failures, open_until, "
                            "last_failure_at, probe_until) "
                            "VALUES (1, 0, ?, ?, 0) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "failures = 0, "
                            "open_until = "
                            "excluded.open_until, "
                            "last_failure_at = "
                            "excluded.last_failure_at, "
                            "probe_until = 0",
                            (now + CIRCUIT_OPEN_SECONDS,
                             now))
                        opened = True
                    else:
                        conn.execute(
                            "INSERT INTO mail_circuit "
                            "(id, failures, open_until, "
                            "last_failure_at, probe_until) "
                            "VALUES (1, ?, 0, ?, 0) "
                            "ON CONFLICT(id) DO UPDATE SET "
                            "failures = excluded.failures, "
                            "open_until = 0, "
                            "last_failure_at = "
                            "excluded.last_failure_at, "
                            "probe_until = 0",
                            (failures, now))
                conn.commit()
                persisted = True
            finally:
                conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=mail_circuit_persist_failed error_type=%s",
            type(exc).__name__)
    with _guard_lock:
        # Mirror every outcome in-process so a later
        # database read failure falls back to real
        # state, not a reset. A stale outcome mirrors
        # nothing: the successor generation stands.
        if stale:
            pass
        elif ok:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = 0.0
            _guard["last_failure_at"] = 0.0
            _guard["probe_until"] = 0.0
        elif opened:
            _guard["consecutive_failures"] = 0
            _guard["open_until"] = (
                time.monotonic() + CIRCUIT_OPEN_SECONDS)
            _guard["last_failure_at"] = time.monotonic()
            _guard["probe_until"] = 0.0
        elif failures is not None:
            _guard["consecutive_failures"] = failures
            _guard["last_failure_at"] = time.monotonic()
            if probe_claim:
                _guard["probe_until"] = 0.0
        elif not persisted:
            now_mono = time.monotonic()
            if _guard["open_until"] > now_mono:
                _guard["last_failure_at"] = now_mono
            elif _guard["open_until"] > 0 and \
                    not probe_claim:
                pass  # stale mirror generation
            elif _guard["open_until"] > 0:
                _guard["open_until"] = (
                    now_mono + CIRCUIT_OPEN_SECONDS)
                _guard["consecutive_failures"] = 0
                _guard["probe_until"] = 0.0
                _guard["last_failure_at"] = now_mono
                opened = True
            else:
                last = _guard.get("last_failure_at", 0.0)
                if not last or now_mono - last > \
                        CIRCUIT_DECAY_SECONDS:
                    _guard["consecutive_failures"] = 0
                _guard["consecutive_failures"] += 1
                _guard["last_failure_at"] = now_mono
                if _guard["consecutive_failures"] >= \
                        CIRCUIT_FAILURES:
                    _guard["open_until"] = (
                        now_mono + CIRCUIT_OPEN_SECONDS)
                    _guard["consecutive_failures"] = 0
                    opened = True
    if opened:
        logger.warning(
            "event=mail_circuit_open seconds=%s",
            CIRCUIT_OPEN_SECONDS,
        )


def usage():
    """(attempts today, daily cap) for the ops page warning.

    Reads the persisted total when the app database is known, so
    the warning stays truthful across a restart.
    """
    today = datetime.datetime.now(datetime.timezone.utc).date()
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
    today = datetime.datetime.now(datetime.timezone.utc).date()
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
