"""Webhook delivery guards: fair queue, circuit breaker, hourly caps.

Extracted verbatim from monitor.py (track ET). monitor re-exports every
name here, so existing callers are unchanged. Patch targets for tests
are this module, where the code now lives.
"""

import collections
import datetime
import hashlib
import logging
import queue
import sqlite3
import threading
import time
from urllib.parse import urlsplit

import dbconn
import timeutil

logger = logging.getLogger(__name__)



# Webhook queue fairness (track CI): one noisy dataset must not
# fill the shared queue or hold both workers while another
# dataset's alert waits. Deliveries drain round-robin across
# datasets, one dataset queues at most half the queue, and one
# dataset delivers at most one at a time. This is drain
# fairness: two datasets at their queued caps still fill the
# queue for a third, and a lone dataset uses one worker by
# design. Track EC: the payload persists in the durable
# job queue (jobqueue.py), so queued work survives a
# restart and the scheduler drains it; the in-memory
# queue is only the fairness/wakeup shim. Excess drops
# are logged, and deliveries already
# queued when the breaker opens still attempt (admission, not
# dequeue, is where the breaker stops work).
WEBHOOK_QUEUE_MAX = 100
WEBHOOK_DATASET_QUEUE_CAP = 50
WEBHOOK_DATASET_INFLIGHT_CAP = 1


class _FairWebhookQueue:
    """Bounded queue draining round-robin across datasets.

    Items are (db_path, dataset_id, alert_id, url, payload).
    put_nowait raises queue.Full at the total bound or the
    per-dataset queued bound. get blocks until a dataset under
    its in-flight bound has work; task_done(item) releases the
    in-flight slot.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._buckets = {}
        self._order = collections.deque()
        self._queued = 0
        self._inflight = {}
        self._unfinished = 0

    @staticmethod
    def _key(item):
        return (str(item[0]), item[1])

    def put_nowait(self, item):
        key = self._key(item)
        with self._cond:
            bucket = self._buckets.get(key)
            if self._queued >= WEBHOOK_QUEUE_MAX or (
                    bucket is not None
                    and len(bucket) >= WEBHOOK_DATASET_QUEUE_CAP):
                raise queue.Full
            if bucket is None:
                bucket = self._buckets[key] = collections.deque()
            if not bucket:
                self._order.append(key)
            bucket.append(item)
            self._queued += 1
            self._unfinished += 1
            self._cond.notify_all()

    def get(self):
        with self._cond:
            while True:
                for _ in range(len(self._order)):
                    key = self._order.popleft()
                    bucket = self._buckets.get(key)
                    if not bucket:
                        continue
                    if self._inflight.get(key, 0) >= \
                            WEBHOOK_DATASET_INFLIGHT_CAP:
                        self._order.append(key)
                        continue
                    item = bucket.popleft()
                    self._queued -= 1
                    self._inflight[key] = \
                        self._inflight.get(key, 0) + 1
                    if bucket:
                        self._order.append(key)
                    return item
                self._cond.wait()

    def task_done(self, item=None):
        with self._cond:
            if item is not None:
                key = self._key(item)
                remaining = self._inflight.get(key, 0) - 1
                if remaining > 0:
                    self._inflight[key] = remaining
                else:
                    self._inflight.pop(key, None)
            # Guard against a double task_done driving counts
            # negative and silently lifting the bounds.
            self._unfinished = max(0, self._unfinished - 1)
            self._cond.notify_all()

    def qsize(self):
        with self._cond:
            return self._queued

    def join(self):
        with self._cond:
            while self._unfinished:
                self._cond.wait()


_webhook_queue = _FairWebhookQueue()

# Hidden-cost guard (track CF): alert webhooks are outbound work a
# runaway alert loop could multiply. Hard hourly caps stop dispatch
# per dataset and across the app, and five consecutive failed
# deliveries open a per-dataset circuit breaker for fifteen minutes
# so a dead endpoint is not retried by every alert. Hourly cap
# state persists in the app database (track CL), like circuit
# breaker state (track CI), so a restart cannot refill the hourly
# budget or reopen a dead endpoint early; the in-process copies
# are only a fallback when the database cannot be read, and are
# keyed by database path so test databases stay isolated.
# Breaker failures decay (track CL): a failure older than one
# hour stops counting toward the consecutive threshold, so five
# failures spread over days no longer pause a healthy endpoint.
WEBHOOK_DATASET_HOURLY_CAP = 120
WEBHOOK_GLOBAL_HOURLY_CAP = 600
WEBHOOK_HOST_HOURLY_CAP = 120
WEBHOOK_CIRCUIT_FAILURES = 5
WEBHOOK_CIRCUIT_OPEN_SECONDS = 900
WEBHOOK_CIRCUIT_DECAY_SECONDS = 3600
# Half-open probe (track CN): when a pause expires, one
# probe delivery is admitted to prove the endpoint again;
# other alerts drop until the probe resolves. A probe
# that never resolves releases its claim after this long
# so a crash cannot wedge the breaker half-open forever.
WEBHOOK_CIRCUIT_PROBE_SECONDS = 60
_webhook_guard_lock = threading.Lock()
_webhook_hits = {}
_webhook_global_hits = {}
_webhook_host_hits = {}
_webhook_failures = {}
_webhook_open_until = {}
_webhook_probe_until = {}
# Admissions granted by the in-process fallback during a
# database outage, waiting to be backfilled into the
# persisted hourly guard on recovery (track CN):
# db path -> [(dataset_id, host, wall time)].
_webhook_pending_backfill = {}
_webhook_circuit_dbs = set()


def _circuit_conn(db_path):

    conn = dbconn.connect(str(db_path), rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS webhook_circuit ("
        "dataset_id INTEGER PRIMARY KEY, "
        "failures INTEGER NOT NULL DEFAULT 0, "
        "open_until REAL NOT NULL DEFAULT 0, "
        "last_failure_at REAL NOT NULL DEFAULT 0, "
        "probe_until REAL NOT NULL DEFAULT 0)")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(webhook_circuit)")}
    if "last_failure_at" not in columns:
        # Pre-decay table (track CL). Existing rows get 0,
        # an unknown failure time, which decays on the
        # next failure instead of counting forever.
        conn.execute(
            "ALTER TABLE webhook_circuit ADD COLUMN "
            "last_failure_at REAL NOT NULL DEFAULT 0")
    if "probe_until" not in columns:
        # Pre-half-open table (track CN). Existing rows
        # get 0: no probe claimed.
        conn.execute(
            "ALTER TABLE webhook_circuit ADD COLUMN "
            "probe_until REAL NOT NULL DEFAULT 0")
    return conn


def _hourly_guard_conn(db_path):

    conn = dbconn.connect(str(db_path), rows=False, synchronous="FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS webhook_hourly_guard ("
        "scope TEXT NOT NULL, "
        "guard_key TEXT NOT NULL, "
        "ts REAL NOT NULL)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "idx_webhook_hourly_guard "
        "ON webhook_hourly_guard (scope, guard_key, ts)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "idx_webhook_hourly_guard_ts "
        "ON webhook_hourly_guard (ts)")
    return conn


def _circuit_state_persisted(db_path, dataset_id):
    """(open_until, probe_until) from the database, (0, 0)
    when no row exists, None when unreadable."""
    try:
        conn = _circuit_conn(db_path)
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?", (dataset_id,)).fetchone()
            conn.commit()
            if not row:
                return (0.0, 0.0)
            return (row[0] or 0.0, row[1] or 0.0)
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _claim_probe_persisted(db_path, dataset_id):
    """Atomically claim the half-open probe slot after a
    pause expires. Returns the claim expiry, or None when
    another delivery already holds the probe (or the row
    changed under us)."""
    now = time.time()
    claim_until = now + WEBHOOK_CIRCUIT_PROBE_SECONDS
    try:
        conn = _circuit_conn(db_path)
        try:
            cur = conn.execute(
                "UPDATE webhook_circuit "
                "SET probe_until = ? "
                "WHERE dataset_id = ? "
                "AND open_until > 0 AND open_until <= ? "
                "AND probe_until <= ?",
                (claim_until, dataset_id, now, now))
            conn.commit()
            if cur.rowcount == 1:
                return claim_until
            return None
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _release_probe_persisted(db_path, dataset_id,
                             claim_until):
    """Give back a probe claim this admission took but did
    not use (an hourly cap stopped the dispatch), so the
    next alert can probe instead of waiting out the
    claim. Only the exact claim is released."""
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute(
                "UPDATE webhook_circuit SET probe_until = 0 "
                "WHERE dataset_id = ? AND probe_until = ?",
                (dataset_id, claim_until))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def _renew_probe_claim(db_path, dataset_id, probe_claim):
    """Revalidate a queued probe claim at delivery time
    (track CP review): a probe that sat in the queue
    past its claim renews only if it still owns the
    slot; a successor claim means this delivery drops
    instead of becoming a second probe. Returns the
    claim to deliver under, or None to drop."""
    if probe_claim is None:
        return None
    key = (str(db_path), dataset_id)
    if probe_claim[0] == "mirror":
        with _webhook_guard_lock:
            current = _webhook_probe_until.get(key, 0.0)
            if current != probe_claim[1]:
                return None
            if current > time.monotonic():
                return probe_claim
            _webhook_probe_until[key] = (
                time.monotonic()
                + WEBHOOK_CIRCUIT_PROBE_SECONDS)
            return ("mirror", _webhook_probe_until[key])
    now = time.time()
    # Verify ownership in the database even when the
    # claim looks unexpired: it may have expired in the
    # queue and a successor may hold the slot now.
    claim_until = max(
        probe_claim[1],
        now + WEBHOOK_CIRCUIT_PROBE_SECONDS)
    try:
        conn = _circuit_conn(db_path)
        try:
            cur = conn.execute(
                "UPDATE webhook_circuit "
                "SET probe_until = ? "
                "WHERE dataset_id = ? "
                "AND probe_until = ? "
                "AND open_until > 0 AND open_until <= ?",
                (claim_until, dataset_id,
                 probe_claim[1], now))
            conn.commit()
            if cur.rowcount != 1:
                return None
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    with _webhook_guard_lock:
        _webhook_probe_until[key] = (
            time.monotonic()
            + WEBHOOK_CIRCUIT_PROBE_SECONDS)
    return ("db", claim_until)


def _hourly_scopes(dataset_id, host):
    """(scope, key, cap, stop reason) rows one dispatch
    counts against. The host key is hashed: the guard table
    must not become a list of customer webhook hosts."""

    scopes = [
        ("dataset", str(dataset_id),
         WEBHOOK_DATASET_HOURLY_CAP, "dataset_capped"),
    ]
    if host:
        scopes.append((
            "host",
            hashlib.sha256(host.encode("utf-8")).hexdigest()[:32],
            WEBHOOK_HOST_HOURLY_CAP, "host_capped"))
    scopes.append((
        "global", "", WEBHOOK_GLOBAL_HOURLY_CAP,
        "global_capped"))
    return scopes


def _hourly_reserve_persisted(db_path, dataset_id, host):
    """Reserve one dispatch against the hourly caps in the
    app database, so a restart cannot refill the budget.
    Returns None when reserved, the stop reason when
    capped, or False when the database cannot be used
    (caller falls back to the in-process counters).
    Admissions made through the fallback during a
    database outage are backfilled here on recovery
    (track CN) before counting, so the persisted caps
    include them; the
    pending list is only cleared once the backfill
    commits, in its own transaction before counting, so
    even a capped dispatch leaves the persisted counts
    truthful. The transactions are short and never span
    network I/O."""
    now = time.time()
    scopes = _hourly_scopes(dataset_id, host)
    with _webhook_guard_lock:
        # Claim the pending rows atomically: concurrent
        # reserves on other threads must not backfill the
        # same admissions twice. They are restored if the
        # backfill transaction fails.
        pending = _webhook_pending_backfill.pop(
            str(db_path), [])
    backfilled = False
    try:
        conn = _hourly_guard_conn(db_path)
        try:
            if pending:
                conn.execute("BEGIN IMMEDIATE")
                # Durable dedup (track CY review): if
                # this exact pending batch already
                # landed (ambiguous commit, caller saw
                # failure and restored the rows), do not
                # write or count it twice.
                _ensure_backfill_meta(conn)
                import hashlib as _hashlib
                fingerprint = _hashlib.sha256(
                    repr(sorted(
                        (str(d), h, repr(t))
                        for d, h, t in pending)
                    ).encode("utf-8")).hexdigest()
                row = conn.execute(
                    "SELECT batch_fingerprint FROM "
                    "webhook_backfill_meta WHERE id = 1"
                ).fetchone()
                if row and row[0] == fingerprint:
                    conn.commit()
                    backfilled = True
                    pending = []
                written = 0
                expired = 0
                for p_dataset, p_host, p_ts in pending:
                    if p_ts <= now - 3600:
                        expired += 1
                        continue
                    written += 1
                    for scope, guard_key, _cap, _r in \
                            _hourly_scopes(
                                p_dataset, p_host):
                        conn.execute(
                            "INSERT INTO "
                            "webhook_hourly_guard "
                            "(scope, guard_key, ts) "
                            "VALUES (?, ?, ?)",
                            (scope, guard_key, p_ts))
                if written:
                    # Last backfill note for the ops page
                    # (track CP), same transaction so the
                    # note never claims a backfill that
                    # did not land. Count and time only.
                    _ensure_backfill_meta(conn)
                    # Backfill history (track CR): last
                    # ten events, same transaction, so the
                    # ops page can show more than the most
                    # recent recovery. Count and time only.
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS "
                        "webhook_backfill_history ("
                        "id INTEGER PRIMARY KEY "
                        "AUTOINCREMENT, "
                        "admissions INTEGER NOT NULL, "
                        "backfilled_at REAL NOT NULL, "
                        "expired INTEGER NOT NULL "
                        "DEFAULT 0)")
                    conn.execute(
                        "INSERT INTO "
                        "webhook_backfill_history "
                        "(admissions, backfilled_at, "
                        "expired) VALUES (?, ?, ?)",
                        (written, now, expired))
                    conn.execute(
                        "DELETE FROM "
                        "webhook_backfill_history WHERE id "
                        "NOT IN (SELECT id FROM "
                        "webhook_backfill_history "
                        "ORDER BY id DESC LIMIT 10)")
                    conn.execute(
                        "INSERT INTO webhook_backfill_meta "
                        "(id, admissions, backfilled_at, "
                        "expired, total_events, "
                        "total_admissions, "
                        "batch_fingerprint) "
                        "VALUES (1, ?, ?, ?, 1, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET "
                        "admissions = excluded.admissions, "
                        "backfilled_at = "
                        "excluded.backfilled_at, "
                        "expired = excluded.expired, "
                        "total_events = "
                        "webhook_backfill_meta.total_events "
                        "+ 1, "
                        "total_admissions = "
                        "webhook_backfill_meta."
                        "total_admissions + "
                        "excluded.admissions, "
                        "batch_fingerprint = "
                        "excluded.batch_fingerprint",
                        (written, now, expired, written,
                         fingerprint))
                conn.commit()
                # Backfill landed: drop exactly the rows
                # written, keeping any appended while it
                # ran.
                backfilled = True
                logger.warning(
                    "event=webhook_hourly_backfill "
                    "admissions=%s", written)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM webhook_hourly_guard "
                "WHERE ts <= ?", (now - 3600,))
            for scope, guard_key, cap, reason in scopes:
                row = conn.execute(
                    "SELECT COUNT(*) FROM "
                    "webhook_hourly_guard WHERE scope = ? "
                    "AND guard_key = ? AND ts > ?",
                    (scope, guard_key, now - 3600)).fetchone()
                if row[0] >= cap:
                    conn.rollback()
                    return reason
            for scope, guard_key, _cap, _reason in scopes:
                conn.execute(
                    "INSERT INTO webhook_hourly_guard "
                    "(scope, guard_key, ts) VALUES (?, ?, ?)",
                    (scope, guard_key, now))
            conn.commit()
            return None
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        if pending and not backfilled:
            # Backfill did not land: restore the claimed
            # rows ahead of any appended meanwhile, so a
            # later reserve retries them exactly once.
            with _webhook_guard_lock:
                queue = _webhook_pending_backfill.setdefault(
                    str(db_path), [])
                queue[:0] = pending
        logger.warning(
            "event=webhook_hourly_persist_failed "
            "error_type=%s", type(exc).__name__)
        return False


def _ensure_backfill_meta(conn):
    """Create/migrate webhook_backfill_meta (tracks CP, CY).

    Lifetime totals (track CY) count every backfill event
    and admission ever written back, so pruning the
    history to the last ten never loses the total. Rows
    recorded before the totals existed are seeded from
    the surviving history, the best record available;
    events already pruned before this migration cannot
    be recovered and are not invented."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "webhook_backfill_meta ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "admissions INTEGER NOT NULL, "
        "backfilled_at REAL NOT NULL, "
        "expired INTEGER NOT NULL DEFAULT 0, "
        "total_events INTEGER NOT NULL DEFAULT 0, "
        "total_admissions INTEGER NOT NULL DEFAULT 0, "
        "batch_fingerprint TEXT NOT NULL DEFAULT '')")
    columns = {
        row[1] for row in conn.execute(
            "PRAGMA table_info(webhook_backfill_meta)")}
    added = False
    for column in ("expired", "total_events",
                   "total_admissions"):
        if column not in columns:
            conn.execute(
                "ALTER TABLE webhook_backfill_meta "
                "ADD COLUMN " + column + " INTEGER "
                "NOT NULL DEFAULT 0")
            added = True
    if "batch_fingerprint" not in columns:
        conn.execute(
            "ALTER TABLE webhook_backfill_meta "
            "ADD COLUMN batch_fingerprint TEXT "
            "NOT NULL DEFAULT ''")
    if added:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS "
            "webhook_backfill_history ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "admissions INTEGER NOT NULL, "
            "backfilled_at REAL NOT NULL, "
            "expired INTEGER NOT NULL DEFAULT 0)")
        conn.execute(
            "UPDATE webhook_backfill_meta SET "
            "total_events = MAX(1, (SELECT COUNT(*) "
            "FROM webhook_backfill_history)), "
            "total_admissions = MAX(admissions, "
            "(SELECT COALESCE(SUM(admissions), 0) "
            "FROM webhook_backfill_history)) "
            "WHERE id = 1 AND total_events = 0")


def last_webhook_backfill(db_path):
    """(admissions, ISO UTC time, expired excluded,
    lifetime events, lifetime admissions) of the last
    hourly-cap
    backfill, or None when none is recorded (track CP).
    Persisted with the backfill itself, so the ops page
    note survives a restart; count and time only."""
    try:
        conn = _hourly_guard_conn(db_path)
        try:
            _ensure_backfill_meta(conn)
            row = conn.execute(
                "SELECT admissions, backfilled_at, "
                "expired, total_events, "
                "total_admissions "
                "FROM webhook_backfill_meta "
                "WHERE id = 1"
            ).fetchone()
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not row:
        return None
    import datetime

    return (row[0], datetime.datetime.fromtimestamp(
        row[1], datetime.timezone.utc).isoformat(),
        row[2] or 0, row[3] or 0, row[4] or 0)


def webhook_backfill_history(db_path, limit=10):
    """Last backfill events, newest first (track CR):
    list of (admissions, ISO UTC time, expired excluded),
    at most ten. Persisted with each backfill; count and
    time only. Empty when none recorded."""
    limit = max(1, min(int(limit), 10))
    try:
        conn = _hourly_guard_conn(db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS "
                "webhook_backfill_history ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "admissions INTEGER NOT NULL, "
                "backfilled_at REAL NOT NULL, "
                "expired INTEGER NOT NULL DEFAULT 0)")
            rows = conn.execute(
                "SELECT admissions, backfilled_at, "
                "expired FROM webhook_backfill_history "
                "ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [
        (row[0], datetime.datetime.fromtimestamp(
            row[1], datetime.timezone.utc).isoformat(),
         row[2] or 0)
        for row in rows]


def _webhook_admit(db_path, dataset_id, url=None,
                   bypass_circuit=False):
    """Reserve one dispatch. Returns (stop reason or None,
    probe claim or None); the claim binds the delivery
    outcome to the breaker generation that admitted it
    (track CN review), so a stale outcome cannot close or
    reopen a breaker that has moved on. Caps count
    logical deliveries; each delivery makes at most two
    attempts inside one five-second deadline."""
    now = time.monotonic()
    key = (str(db_path), dataset_id)
    host = (urlsplit(url).hostname or "").lower() if url else ""
    # Normalize aliases so one endpoint cannot dodge the
    # per-host cap with a trailing dot or IDNA spelling.
    host = host.rstrip(".")
    if host:
        try:
            import ipaddress

            host = str(ipaddress.ip_address(host))
        except ValueError:
            try:
                host = host.encode("idna").decode("ascii")
            except (UnicodeError, ValueError):
                pass
    # Half-open probe (track CN): an expired pause admits
    # one probe delivery; while that probe is unresolved
    # other alerts drop as circuit_probe. The claim is
    # taken before the hourly reserve and handed back if
    # a cap stops this dispatch, so a capped probe does
    # not wedge the breaker until the claim expires.
    probe_claim = None
    probe_mirror = False
    if not bypass_circuit:
        state = _circuit_state_persisted(db_path, dataset_id)
        wall = time.time()
        if state is not None:
            open_until, probe_until = state
            # Mirror/database handover (track CN review):
            # a probe or pause claimed in the mirror
            # during an outage still binds admissions
            # after recovery, and persisted state is
            # mirrored so a later outage is not blind.
            with _webhook_guard_lock:
                mirror_open = _webhook_open_until.get(
                    key, 0.0)
                mirror_probe = _webhook_probe_until.get(
                    key, 0.0)
                if open_until > wall:
                    _webhook_open_until[key] = (
                        now + (open_until - wall))
                if probe_until > wall:
                    _webhook_probe_until[key] = (
                        now + (probe_until - wall))
            # A mirror pause with an expired persisted
            # pause is the same pause copied; the
            # database wins. A mirror pause with no
            # persisted pause opened during an outage
            # and still binds.
            if open_until > wall or (
                    open_until == 0 and now < mirror_open):
                return ("circuit_open", None)
            if open_until > 0 or mirror_open > 0:
                if probe_until > wall or (
                        probe_until == 0
                        and now < mirror_probe):
                    return ("circuit_probe", None)
                if open_until > 0:
                    probe_claim = _claim_probe_persisted(
                        db_path, dataset_id)
                    if probe_claim is None:
                        return ("circuit_probe", None)
                    with _webhook_guard_lock:
                        _webhook_probe_until[key] = (
                            now
                            + WEBHOOK_CIRCUIT_PROBE_SECONDS)
                else:
                    # Expired pause exists only in the
                    # mirror (database was down when it
                    # opened): claim the probe there.
                    with _webhook_guard_lock:
                        _webhook_probe_until[key] = (
                            now
                            + WEBHOOK_CIRCUIT_PROBE_SECONDS)
                    probe_mirror = True
        else:
            with _webhook_guard_lock:
                open_until = _webhook_open_until.get(
                    key, 0.0)
                if now < open_until:
                    return ("circuit_open", None)
                if open_until > 0:
                    if now < _webhook_probe_until.get(
                            key, 0.0):
                        return ("circuit_probe", None)
                    _webhook_probe_until[key] = (
                        now + WEBHOOK_CIRCUIT_PROBE_SECONDS)
                    probe_mirror = True
    with _webhook_guard_lock:
        _webhook_circuit_dbs.add(str(db_path))
    reserved = _hourly_reserve_persisted(
        db_path, dataset_id, host)
    if isinstance(reserved, str):
        if probe_claim is not None:
            _release_probe_persisted(
                db_path, dataset_id, probe_claim)
        with _webhook_guard_lock:
            _webhook_probe_until.pop(key, None)
        return (reserved, None)
    with _webhook_guard_lock:
        hits = _webhook_hits.setdefault(key, collections.deque())
        global_hits = _webhook_global_hits.setdefault(
            str(db_path), collections.deque())
        host_hits = _webhook_host_hits.setdefault(
            (str(db_path), host), collections.deque())
        for deque_ in (hits, global_hits, host_hits):
            while deque_ and deque_[0] <= now - 3600:
                deque_.popleft()
        if reserved is False:
            # Database unusable: the in-process counters
            # still stop volume until the next restart.
            capped = None
            if len(hits) >= WEBHOOK_DATASET_HOURLY_CAP:
                capped = "dataset_capped"
            elif host and len(host_hits) >= \
                    WEBHOOK_HOST_HOURLY_CAP:
                capped = "host_capped"
            elif len(global_hits) >= \
                    WEBHOOK_GLOBAL_HOURLY_CAP:
                capped = "global_capped"
            if capped:
                _webhook_probe_until.pop(key, None)
                if probe_claim is not None:
                    _release_probe_persisted(
                        db_path, dataset_id, probe_claim)
                return (capped, None)
            # Remember the fallback admission so the
            # persisted hourly guard can be backfilled
            # on recovery (track CN). Bounded by the
            # same caps that admitted it; entries older
            # than the window are pruned here.
            wall = time.time()
            pending = _webhook_pending_backfill.setdefault(
                str(db_path), [])
            pending[:] = [
                row for row in pending
                if row[2] > wall - 3600]
            pending.append((dataset_id, host, wall))
        # Mirror every admission in-process so a later
        # database failure falls back to real state.
        hits.append(now)
        global_hits.append(now)
        if host:
            host_hits.append(now)
        claim = None
        if probe_claim is not None:
            claim = ("db", probe_claim)
        elif probe_mirror:
            claim = ("mirror",
                     _webhook_probe_until.get(key, 0.0))
        return (None, claim)


def _note_webhook_outcome(db_path, dataset_id, result,
                          probe_claim=None, bypass=False):
    if not isinstance(result, dict):
        return
    key = (str(db_path), dataset_id)
    opened = False
    failures = None
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                "SELECT failures, last_failure_at, "
                "open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?",
                (dataset_id,)).fetchone()
            # Generation binding (track CN review): an
            # outcome closes or reopens the breaker only
            # for the probe generation that admitted it,
            # or a privileged test send. A stale queued
            # outcome must not steal a successor probe.
            claim_matches = bool(
                probe_claim and row and (
                    (probe_claim[0] == "db"
                     and row[3] == probe_claim[1])
                    or (probe_claim[0] == "mirror"
                        and not row[3])))
            if result.get("ok"):
                stale = bool(
                    row and not bypass
                    and not claim_matches
                    and (row[2] > now
                         or (row[2] > 0 and row[3] > now)))
                if not stale:
                    conn.execute(
                        "DELETE FROM webhook_circuit "
                        "WHERE dataset_id = ?", (dataset_id,))
                else:
                    conn.commit()
                    return
            else:
                if row and row[2] > now:
                    # Already paused: a queued delivery
                    # failing now must not extend the
                    # pause or count toward reopening.
                    # Admission already stops new work;
                    # the pause ends at the named time.
                    conn.execute(
                        "UPDATE webhook_circuit SET "
                        "last_failure_at = ? "
                        "WHERE dataset_id = ?",
                        (now, dataset_id))
                    conn.commit()
                    with _webhook_guard_lock:
                        _webhook_failures.pop(key, None)
                    return
                if row and row[2] > 0 and \
                        not (bypass or claim_matches):
                    # Stale failure from an earlier
                    # generation: a successor probe owns
                    # the breaker now; do not reopen or
                    # clear its claim.
                    conn.commit()
                    return
                if row and row[2] > 0:
                    # Half-open probe failed (track CN):
                    # the pause had expired and this
                    # delivery was proving the endpoint.
                    # Reopen for a full pause instead of
                    # counting one failure and letting
                    # the next alert straight through.
                    conn.execute(
                        "UPDATE webhook_circuit SET "
                        "failures = 0, open_until = ?, "
                        "probe_until = 0, "
                        "last_failure_at = ? "
                        "WHERE dataset_id = ?",
                        (now + WEBHOOK_CIRCUIT_OPEN_SECONDS,
                         now, dataset_id))
                    conn.commit()
                    opened = True
                    with _webhook_guard_lock:
                        _webhook_circuit_dbs.add(
                            str(db_path))
                        _webhook_failures.pop(key, None)
                        _webhook_probe_until.pop(key, None)
                        _webhook_open_until[key] = (
                            time.monotonic()
                            + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    logger.warning(
                        "event=webhook_circuit_open "
                        "dataset_id=%s seconds=%s",
                        dataset_id,
                        WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    return
                # Decay (track CL): only failures inside
                # the last hour count as consecutive. A
                # stored count with no failure time
                # (pre-decay row) decays the same way.
                if row and row[1] and now - row[1] <= \
                        WEBHOOK_CIRCUIT_DECAY_SECONDS:
                    failures = row[0] + 1
                else:
                    failures = 1
                if failures >= WEBHOOK_CIRCUIT_FAILURES:
                    conn.execute(
                        "INSERT INTO webhook_circuit "
                        "(dataset_id, failures, open_until, "
                        "last_failure_at) "
                        "VALUES (?, 0, ?, ?) "
                        "ON CONFLICT(dataset_id) "
                        "DO UPDATE SET failures = 0, "
                        "open_until = excluded.open_until, "
                        "probe_until = 0, "
                        "last_failure_at = "
                        "excluded.last_failure_at",
                        (dataset_id,
                         now + WEBHOOK_CIRCUIT_OPEN_SECONDS,
                         now))
                    opened = True
                else:
                    conn.execute(
                        "INSERT INTO webhook_circuit "
                        "(dataset_id, failures, open_until, "
                        "last_failure_at) "
                        "VALUES (?, ?, 0, ?) "
                        "ON CONFLICT(dataset_id) "
                        "DO UPDATE SET "
                        "failures = excluded.failures, "
                        "last_failure_at = "
                        "excluded.last_failure_at",
                        (dataset_id, failures, now))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=webhook_circuit_persist_failed error_type=%s",
            type(exc).__name__)
        with _webhook_guard_lock:
            mirror_claim = bool(
                probe_claim and probe_claim[0] == "mirror"
                and _webhook_probe_until.get(key)
                == probe_claim[1])
            if result.get("ok"):
                stale = bool(
                    not bypass and not mirror_claim
                    and (time.monotonic()
                         < _webhook_open_until.get(key, 0.0)
                         or (0 < _webhook_open_until.get(
                             key, 0.0)
                             <= time.monotonic()
                             and time.monotonic()
                             < _webhook_probe_until.get(
                                 key, 0.0))))
                if stale:
                    return
                _webhook_failures.pop(key, None)
                _webhook_open_until.pop(key, None)
                _webhook_probe_until.pop(key, None)
                return
            if _webhook_open_until.get(key, 0.0) > 0 and \
                    time.monotonic() >= \
                    _webhook_open_until[key] and \
                    (bypass or mirror_claim):
                # Half-open probe failed with the
                # database unreadable: reopen in the
                # mirror for a full pause (track CN).
                _webhook_open_until[key] = (
                    time.monotonic()
                    + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                _webhook_probe_until.pop(key, None)
                _webhook_failures.pop(key, None)
                opened = True
                failures = None
                count = None
            elif _webhook_open_until.get(key, 0.0) > 0 and \
                    time.monotonic() >= \
                    _webhook_open_until[key]:
                # Stale generation failure; successor
                # probe owns the mirror breaker.
                return
            else:
                count, last = _webhook_failures.get(
                    key, (0, 0.0))
            if count is not None:
                if last and time.monotonic() - last <= \
                        WEBHOOK_CIRCUIT_DECAY_SECONDS:
                    failures = count + 1
                else:
                    failures = 1
                if failures >= WEBHOOK_CIRCUIT_FAILURES:
                    _webhook_open_until[key] = (
                        time.monotonic()
                        + WEBHOOK_CIRCUIT_OPEN_SECONDS)
                    _webhook_failures.pop(key, None)
                    opened = True
                else:
                    _webhook_failures[key] = (
                        failures, time.monotonic())
    with _webhook_guard_lock:
        _webhook_circuit_dbs.add(str(db_path))
        # Mirror every outcome in-process so a later database
        # read failure falls back to real state, not a reset.
        if result.get("ok"):
            _webhook_failures.pop(key, None)
            _webhook_open_until.pop(key, None)
            _webhook_probe_until.pop(key, None)
        elif opened:
            _webhook_failures.pop(key, None)
            _webhook_open_until[key] = (
                time.monotonic() + WEBHOOK_CIRCUIT_OPEN_SECONDS)
        elif failures is not None:
            _webhook_failures[key] = (
                failures, time.monotonic())
    if opened:
        logger.warning(
            "event=webhook_circuit_open dataset_id=%s seconds=%s",
            dataset_id, WEBHOOK_CIRCUIT_OPEN_SECONDS)


def webhook_circuit_resume(db_path, dataset_id):
    """ISO UTC time the dataset's webhook pause ends, or None.

    Reads the persisted breaker first; when the database is
    unreadable, falls back to the in-process mirror so the
    dataset page still names a resume time.
    """
    import datetime

    try:
        conn = _circuit_conn(db_path)
        try:
            row = conn.execute(
                "SELECT open_until, probe_until "
                "FROM webhook_circuit "
                "WHERE dataset_id = ?", (dataset_id,)).fetchone()
            conn.commit()
        finally:
            conn.close()
        if row and row[0] > time.time():
            return datetime.datetime.fromtimestamp(
                row[0], datetime.timezone.utc).isoformat()
        if row:
            return None
    except sqlite3.Error:
        pass
    with _webhook_guard_lock:
        until = _webhook_open_until.get(
            (str(db_path), dataset_id), 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        return None
    return (
        timeutil.utc_now()
        + datetime.timedelta(seconds=remaining)).isoformat()


def webhook_circuit_probe_until(db_path, dataset_id):
    """ISO UTC time the half-open probe claim ends, or
    None when no probe is in flight (track CN). Separate
    from the pause resume time so the dataset page can
    say a recovery test is running instead of implying
    sending resumes at that time."""
    import datetime

    state = _circuit_state_persisted(db_path, dataset_id)
    if state is not None:
        open_until, probe_until = state
        if open_until > 0 and open_until <= time.time() \
                and probe_until > time.time():
            return datetime.datetime.fromtimestamp(
                probe_until,
                datetime.timezone.utc).isoformat()
        return None
    with _webhook_guard_lock:
        until = _webhook_probe_until.get(
            (str(db_path), dataset_id), 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        return None
    return (
        timeutil.utc_now()
        + datetime.timedelta(seconds=remaining)).isoformat()


def reset_webhook_circuit(db_path, dataset_id):
    """Clear one dataset's breaker, e.g. after its webhook URL
    changes: a new endpoint must not inherit the old one's
    pause."""
    with _webhook_guard_lock:
        _webhook_failures.pop((str(db_path), dataset_id), None)
        _webhook_open_until.pop((str(db_path), dataset_id), None)
        _webhook_probe_until.pop((str(db_path), dataset_id), None)
    try:
        conn = _circuit_conn(db_path)
        try:
            conn.execute(
                "DELETE FROM webhook_circuit WHERE dataset_id = ?",
                (dataset_id,))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "event=webhook_circuit_reset_failed error_type=%s",
            type(exc).__name__)


def _reset_webhook_guards():
    """Test hook: clear cap and circuit state between cases."""
    with _webhook_guard_lock:
        _webhook_hits.clear()
        _webhook_global_hits.clear()
        _webhook_host_hits.clear()
        _webhook_failures.clear()
        _webhook_open_until.clear()
        _webhook_probe_until.clear()
        _webhook_pending_backfill.clear()
        dbs = list(_webhook_circuit_dbs)
        _webhook_circuit_dbs.clear()
    for db_path in dbs:
        try:
            conn = _circuit_conn(db_path)
            try:
                conn.execute("DELETE FROM webhook_circuit")
                conn.commit()
            finally:
                conn.close()
            conn = _hourly_guard_conn(db_path)
            try:
                conn.execute(
                    "DELETE FROM webhook_hourly_guard")
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass

