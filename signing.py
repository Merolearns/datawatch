"""Webhook signing secrets (track EI store split).

Extracted verbatim from store.py; store re-exports every name here so
existing callers are unchanged. Leaf dependencies only: dbconn,
timeutil, audit, and the standard library.
"""

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import audit as _audit_module
import dbconn
import timeutil

_audit = _audit_module._audit
_add_column_if_missing = dbconn.add_column_if_missing


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


_connect = dbconn.connect


# --- Webhook signing secrets (track DA) ---
#
# A signing secret cannot be stored as a plain hash the way
# an API key is: the server needs the secret itself to
# compute each delivery signature. It is encrypted at rest
# under a subkey derived from the app secret, with a hashed
# fingerprint for identification. The raw secret is shown
# once at generation and never rendered, exported, or
# logged again. Without DATAWATCH_SECRET the encryption
# key is per-process, matching the ephemeral session
# secret, so a restart makes stored secrets undecryptable
# and deliveries pause until rotation. Track DC adds
# rotation overlap: the previous secret, encrypted the
# same way, keeps signing beside the new one until an
# owner-chosen window ends or the owner ends it early.

_EPHEMERAL_SIGNING_SALT = secrets.token_bytes(32)


def _signing_keys():
    """Separate encryption and MAC subkeys (track DA
    review), domain-separated from every other use of
    the app secret."""
    secret = os.environ.get("DATAWATCH_SECRET", "")
    root = (secret.encode("utf-8") if secret
            else _EPHEMERAL_SIGNING_SALT)
    derive = lambda label: hmac.new(
        root, label, hashlib.sha256).digest()
    return (
        derive(b"datawatch/webhook-signing-encryption/key/v1"),
        derive(b"datawatch/webhook-signing-mac/key/v1"),
    )


def _signing_keystream(key, nonce, length):
    out = b""
    counter = 0
    while len(out) < length:
        out += hmac.new(
            key, b"stream" + nonce
            + counter.to_bytes(4, "big"),
            hashlib.sha256).digest()
        counter += 1
    return out[:length]


def _encrypt_signing_secret(raw, dataset_id,
                            slot="current"):
    enc_key, mac_key = _signing_keys()
    nonce = secrets.token_bytes(16)
    plain = raw.encode("utf-8")
    stream = _signing_keystream(enc_key, nonce, len(plain))
    cipher = bytes(a ^ b for a, b in zip(plain, stream))
    # AAD binds the ciphertext to its dataset and slot
    # (track DC review), so a row transplanted to
    # another dataset, or a previous secret swapped
    # into the current slot, cannot decrypt.
    mac = hmac.new(
        mac_key,
        b"mac" + str(dataset_id).encode("ascii")
        + b"." + slot.encode("ascii")
        + b"." + nonce + cipher,
        hashlib.sha256).digest()
    encode = lambda part: base64.urlsafe_b64encode(
        part).decode("ascii").rstrip("=")
    return ".".join(
        ("v1", encode(nonce), encode(cipher), encode(mac)))


def _decrypt_signing_secret(stored, dataset_id,
                            slot="current"):
    try:
        version, nonce_s, cipher_s, mac_s = stored.split(".")
        if version != "v1":
            return None
        decode = lambda part: base64.urlsafe_b64decode(
            part + "=" * (-len(part) % 4))
        nonce, cipher, mac = (
            decode(nonce_s), decode(cipher_s), decode(mac_s))
    except (ValueError, AttributeError):
        return None
    enc_key, mac_key = _signing_keys()
    candidates = [
        b"mac" + str(dataset_id).encode("ascii")
        + b"." + slot.encode("ascii")
        + b"." + nonce + cipher]
    if slot == "current":
        # Secrets stored before slot binding (track
        # DA) carry dataset-only AAD; they still
        # decrypt as current and gain slot binding
        # at the next rotation.
        candidates.append(
            b"mac" + str(dataset_id).encode("ascii")
            + b"." + nonce + cipher)
    if not any(hmac.compare_digest(
            mac,
            hmac.new(mac_key, material,
                     hashlib.sha256).digest())
            for material in candidates):
        return None
    stream = _signing_keystream(enc_key, nonce, len(cipher))
    try:
        return bytes(
            a ^ b for a, b in zip(cipher, stream)
        ).decode("utf-8")
    except UnicodeDecodeError:
        return None


def signing_secret_fingerprint(raw):
    return hashlib.sha256(
        raw.encode("utf-8")).hexdigest()[:12]


SIGNING_OVERLAP_CHOICES = (0, 3600, 86400, 604800)


class SigningStateChanged(Exception):
    """The signing state changed under a transition
    (track DC review): a concurrent rotate, revoke,
    or end-overlap won, so this attempt must refuse
    plainly instead of overwriting the winner."""


_SIGNING_ANY = object()


def _signing_moment(now):
    if now is None:
        return timeutil.utc_now()
    if isinstance(now, str):
        parsed = datetime.fromisoformat(now)
    else:
        parsed = now
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ensure_signing_columns(conn):
    # Databases created before track DC gain the
    # overlap columns on first signing access, so a
    # deploy never waits on a separate migration.
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_signing_secrets'"
    ).fetchone():
        return False
    columns = [row["name"] for row in conn.execute(
        "PRAGMA table_info(webhook_signing_secrets)")]
    for column in ("previous_secret_enc",
                   "previous_fingerprint",
                   "overlap_until"):
        if column not in columns:
            try:
                conn.execute(
                    "ALTER TABLE webhook_signing_secrets"
                    f" ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError:
                # A concurrent first access added it;
                # migration is idempotent, proceed
                # (track DC review).
                columns = [row["name"] for row in
                           conn.execute(
                               "PRAGMA table_info("
                               "webhook_signing_secrets)")]
                if column not in columns:
                    raise
    return True


def _purge_expired_overlap(conn, dataset_id, moment):
    """Clear a previous secret whose overlap window
    has ended, audited once. The conditional update
    is the claim, so concurrent readers cannot audit
    the same expiry twice (track DC)."""
    row = conn.execute(
        "SELECT previous_fingerprint, overlap_until"
        " FROM webhook_signing_secrets"
        " WHERE dataset_id = ?", (dataset_id,),
    ).fetchone()
    if (row is None or not row["overlap_until"]
            or row["overlap_until"] > moment.isoformat()):
        return False
    cur = conn.execute(
        "UPDATE webhook_signing_secrets SET"
        " previous_secret_enc = NULL,"
        " previous_fingerprint = NULL,"
        " overlap_until = NULL"
        " WHERE dataset_id = ? AND overlap_until = ?"
        " AND previous_fingerprint IS ?",
        (dataset_id, row["overlap_until"],
         row["previous_fingerprint"]))
    if cur.rowcount:
        _audit(
            conn, "webhook_signing_overlap_expired",
            "Webhook signing overlap ended at its "
            "scheduled time",
            dataset_id=dataset_id,
            previous_fingerprint=(
                row["previous_fingerprint"]),
            overlap_until=row["overlap_until"])
    return cur.rowcount > 0


def _ensure_signing_purge_meta(conn):
    # Last daily purge run (track DJ) plus the
    # in-flight run record (track DL), created
    # lazily so databases from before these tracks
    # gain it on first purge or ops read.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS"
        " signing_overlap_purge_meta ("
        " id INTEGER PRIMARY KEY CHECK (id = 1),"
        " last_run_at TEXT,"
        " last_count INTEGER NOT NULL DEFAULT 0,"
        " run_started_at TEXT,"
        " run_batches INTEGER NOT NULL DEFAULT 0,"
        " run_purged INTEGER NOT NULL DEFAULT 0,"
        " run_retries INTEGER NOT NULL DEFAULT 0,"
        " run_token TEXT, run_progress_at TEXT,"
        " run_reset_date TEXT,"
        " last_interrupted_at TEXT,"
        " last_interrupted_purged INTEGER)")
    for column, ddl in (
            ("run_started_at", "TEXT"),
            ("run_batches",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_purged",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_retries",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_token", "TEXT"),
            ("run_progress_at", "TEXT"),
            ("run_reset_date", "TEXT"),
            ("last_interrupted_at", "TEXT"),
            ("last_interrupted_purged", "INTEGER")):
        _add_column_if_missing(
            conn, "signing_overlap_purge_meta",
            column, ddl)


def _record_signing_purge_start(conn, moment, retry):
    # Persisted in its own transaction before any
    # batch work (track DL), so a crash after some
    # batches commit still leaves a partial record
    # instead of looking like the purge never ran.
    # The start is an ownership claim (track DL
    # review): a run whose heartbeat is fresh owns
    # the record, and a second purge (daily, retry,
    # another replica, a restart) refuses instead
    # of overwriting its counters. Only the owning
    # token may write progress or completion. A
    # retry increments the retry count atomically
    # in this claim, before any batch work, and
    # keeps the cumulative batches/purged of the
    # logical run. A fresh run resets retries only
    # once per scheduled date, so a restart or a
    # repeated daily fire cannot reset the bound.
    # Returns (token, base_batches, base_purged),
    # or None when another run owns the record.
    _ensure_signing_purge_meta(conn)
    row = conn.execute(
        "SELECT * FROM signing_overlap_purge_meta"
        " WHERE id = 1").fetchone()
    row = dict(row) if row is not None else {}
    if row.get("run_started_at"):
        heartbeat = row.get("run_progress_at") \
            or row["run_started_at"]
        try:
            age = (moment - _signing_moment(
                heartbeat)).total_seconds()
        except (TypeError, ValueError):
            age = None
        if age is not None and age <= \
                SIGNING_PURGE_INTERRUPTED_SECONDS:
            return None
    today = moment.date().isoformat()
    if retry:
        retries = (row.get("run_retries") or 0) + 1
        base_batches = row.get("run_batches") or 0
        base_purged = row.get("run_purged") or 0
        reset_date = row.get("run_reset_date")
        interrupted_at = row.get("run_started_at")
        interrupted_purged = base_purged
    else:
        retries = (0 if row.get("run_reset_date")
                   != today
                   else row.get("run_retries") or 0)
        base_batches = 0
        base_purged = 0
        reset_date = today
        interrupted_at = row.get(
            "last_interrupted_at")
        interrupted_purged = row.get(
            "last_interrupted_purged")
    token = secrets.token_hex(8)
    conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at,"
        "  run_reset_date, last_interrupted_at,"
        "  last_interrupted_purged)"
        " VALUES (1, '', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " run_started_at = excluded.run_started_at,"
        " run_batches = excluded.run_batches,"
        " run_purged = excluded.run_purged,"
        " run_retries = excluded.run_retries,"
        " run_token = excluded.run_token,"
        " run_progress_at = excluded.run_progress_at,"
        " run_reset_date = excluded.run_reset_date,"
        " last_interrupted_at ="
        "  excluded.last_interrupted_at,"
        " last_interrupted_purged ="
        "  excluded.last_interrupted_purged",
        (moment.isoformat(), base_batches,
         base_purged, retries, token,
         moment.isoformat(), reset_date,
         interrupted_at, interrupted_purged))
    return token, base_batches, base_purged


def _record_signing_purge_progress(conn, token,
                                   batches, purged,
                                   moment):
    # Written inside the batch transaction (track
    # DL), so progress commits atomically with the
    # batch it counts and a rolled-back batch is
    # never claimed. The heartbeat moves with it,
    # so interrupted means no progress, not merely
    # a long run (track DL review). Only the
    # owning token may write.
    cur = conn.execute(
        "UPDATE signing_overlap_purge_meta SET"
        " run_batches = ?, run_purged = ?,"
        " run_progress_at = ?"
        " WHERE id = 1 AND run_token = ?",
        (batches, purged, moment.isoformat(), token))
    if not cur.rowcount:
        raise RuntimeError(
            "signing purge ownership lost")


def _record_signing_purge_run(conn, moment, count,
                              token=None):
    _ensure_signing_purge_meta(conn)
    cur = conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at)"
        " VALUES (1, ?, ?, NULL, 0, 0, 0, NULL, NULL)"
        " ON CONFLICT(id) DO UPDATE SET"
        " last_run_at = excluded.last_run_at,"
        " last_count = excluded.last_count,"
        " run_started_at = NULL, run_batches = 0,"
        " run_purged = 0, run_retries = 0,"
        " run_token = NULL, run_progress_at = NULL"
        + (" WHERE signing_overlap_purge_meta"
           ".run_token = ?" if token else ""),
        (moment.isoformat(), count)
        + ((token,) if token else ()))
    if token and not cur.rowcount:
        raise RuntimeError(
            "signing purge ownership lost")


# Bounded batches per purge transaction (track DF).
SIGNING_PURGE_BATCH = 100
# A purge normally finishes in seconds. A started
# run with no batch progress for ten minutes was
# interrupted, not merely slow (track DL).
SIGNING_PURGE_INTERRUPTED_SECONDS = 600
# Hourly retries of an interrupted purge stop
# after three, so a purge that crashes every time
# cannot spin forever; the next daily run starts
# fresh (track DL).
SIGNING_PURGE_MAX_RETRIES = 3


def purge_expired_signing_overlaps(db_path, now=None,
                                   retry=False):
    """Clear every previous signing secret whose
    overlap window has ended, audited once each
    (track DF). Dormant datasets used to keep the
    encrypted previous secret until their next
    signing access; the scheduler runs this daily
    so expiry removes it on schedule. Active
    overlaps are untouched. Returns the count
    purged by this attempt. The run time and
    count are persisted (track DJ) even when
    nothing was expired, so the ops page can tell
    a quiet purge from a scheduler that stopped
    running. The start and per-batch progress are
    persisted too (track DL): a crash after some
    batches commit leaves a partial record the
    ops page can name and the scheduler can retry
    within the hour, bounded, instead of no
    record at all. The expiry cutoff is fixed at
    the run start, so scope never expands
    mid-run. A second purge while one owns the
    record with a fresh heartbeat refuses and
    returns 0."""
    moment = _signing_moment(now)
    purged = 0
    batches = 0
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _ensure_signing_columns(conn):
            # No signing table: counts stay
            # unavailable and no run is recorded,
            # so a missing table is never masked
            # by a fresh purge time (track DJ).
            # The ops page names the missing
            # table as needing operator
            # attention, so this is not silent.
            return 0
        claim = _record_signing_purge_start(
            conn, moment, retry)
    if claim is None:
        return 0
    token, base_batches, base_purged = claim
    # Bounded batches, each its own transaction
    # (track DF review): a large backlog never holds
    # the write lock against rotations for long, and
    # one bad row cannot roll back every purge.
    while True:
        with _connect(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            dataset_ids = [row["dataset_id"] for row in
                           conn.execute(
                "SELECT dataset_id"
                " FROM webhook_signing_secrets"
                " WHERE overlap_until IS NOT NULL"
                " AND overlap_until <= ?"
                " ORDER BY overlap_until LIMIT ?",
                (moment.isoformat(),
                 SIGNING_PURGE_BATCH))]
            if not dataset_ids:
                # Completion count is cumulative
                # across retries of the logical
                # run (track DL review), so a
                # crash after the final batch
                # cannot record a misleading zero.
                _record_signing_purge_run(
                    conn, moment,
                    base_purged + purged, token)
                return purged
            for dataset_id in dataset_ids:
                if _purge_expired_overlap(
                        conn, dataset_id, moment):
                    purged += 1
            batches += 1
            _record_signing_purge_progress(
                conn, token, base_batches + batches,
                base_purged + purged, moment)


def signing_overlap_counts(db_path, now=None):
    """Active and expired-pending-purge overlap
    counts for the ops page (track DF), counts
    only, never fingerprints or secrets. None
    when the signing table or overlap columns are
    missing, so the page says unavailable instead
    of a misleading zero (track DF review)."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'webhook_signing_secrets'"
        ).fetchone():
            return None
        columns = [row["name"] for row in conn.execute(
            "PRAGMA table_info("
            "webhook_signing_secrets)")]
        if "overlap_until" not in columns:
            return None
        row = conn.execute(
            "SELECT"
            " SUM(CASE WHEN overlap_until > ?"
            "   THEN 1 ELSE 0 END) AS active,"
            " SUM(CASE WHEN overlap_until <= ?"
            "   THEN 1 ELSE 0 END) AS expired"
            " FROM webhook_signing_secrets"
            " WHERE previous_secret_enc IS NOT NULL"
            " AND overlap_until IS NOT NULL",
            (moment.isoformat(), moment.isoformat()),
        ).fetchone()
    return {"active": row["active"] or 0,
            "expired_pending": row["expired"] or 0}


# A daily purge that has not run for over a day
# and a half while expired secrets wait means the
# scheduler is stuck, not merely between runs
# (track DJ).
SIGNING_PURGE_STUCK_SECONDS = 36 * 3600


def signing_overlap_purge_status(db_path, now=None):
    """Overlap counts plus purge visibility for
    the ops page (track DJ): oldest expired age,
    last purge run time and count, and whether
    the scheduler looks stuck. Counts and times
    only, never fingerprints or secrets. None
    when the signing table or overlap columns
    are missing, matching signing_overlap_counts,
    so the page says unavailable instead of a
    misleading zero."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        # One read snapshot (track DJ review), so
        # counts and heartbeat cannot straddle a
        # purge commit.
        conn.execute("BEGIN")
        if not conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'webhook_signing_secrets'"
        ).fetchone():
            return None
        columns = [row["name"] for row in conn.execute(
            "PRAGMA table_info("
            "webhook_signing_secrets)")]
        if "overlap_until" not in columns:
            return None
        row = conn.execute(
            "SELECT"
            " SUM(CASE WHEN overlap_until > ?"
            "   THEN 1 ELSE 0 END) AS active,"
            " SUM(CASE WHEN overlap_until <= ?"
            "   THEN 1 ELSE 0 END) AS expired,"
            " MIN(CASE WHEN overlap_until <= ?"
            "   THEN overlap_until END)"
            "   AS oldest_expired,"
            " SUM(CASE WHEN overlap_until IS NULL"
            "   THEN 1 ELSE 0 END) AS no_expiry"
            " FROM webhook_signing_secrets"
            " WHERE previous_secret_enc IS NOT NULL",
            (moment.isoformat(), moment.isoformat(),
             moment.isoformat()),
        ).fetchone()
        last_run_at = None
        last_count = None
        run_started_at = None
        run_batches = 0
        run_purged = 0
        run_retries = 0
        run_progress_at = None
        last_interrupted_at = None
        last_interrupted_purged = None
        if conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'signing_overlap_purge_meta'"
        ).fetchone():
            meta = conn.execute(
                "SELECT *"
                " FROM signing_overlap_purge_meta"
                " WHERE id = 1").fetchone()
            if meta is not None:
                meta = dict(meta)
                # An empty stamp is the placeholder
                # a first in-flight run inserts
                # before any run has completed
                # (track DL), never a real time.
                last_run_at = meta.get(
                    "last_run_at") or None
                last_count = meta.get("last_count")
                if last_run_at is None:
                    last_count = None
                run_started_at = meta.get(
                    "run_started_at") or None
                run_batches = meta.get(
                    "run_batches") or 0
                run_purged = meta.get(
                    "run_purged") or 0
                run_retries = meta.get(
                    "run_retries") or 0
                run_progress_at = meta.get(
                    "run_progress_at") or None
                last_interrupted_at = meta.get(
                    "last_interrupted_at") or None
                last_interrupted_purged = meta.get(
                    "last_interrupted_purged")
    expired = row["expired"] or 0

    def _age(value):
        # Malformed or far-future stamps are a
        # degraded state, never a negative age
        # that suppresses the warning (track DJ
        # review).
        try:
            return int((moment - _signing_moment(
                value)).total_seconds())
        except (TypeError, ValueError):
            return None

    oldest_age = (_age(row["oldest_expired"])
                  if row["oldest_expired"] else None)
    last_age = _age(last_run_at) if last_run_at \
        else None
    # Interrupted is measured from the last batch
    # heartbeat, not the start (track DL review):
    # a long healthy purge keeps moving it.
    heartbeat = run_progress_at or run_started_at
    run_age = _age(heartbeat) if heartbeat else None
    degraded_time = bool(
        (row["oldest_expired"]
         and oldest_age is None)
        or (last_run_at and last_age is None)
        or (heartbeat and run_age is None)
        or (last_age is not None and last_age < -300)
        or (run_age is not None and run_age < -300)
        or (oldest_age is not None
            and oldest_age < -300))
    if oldest_age is not None:
        oldest_age = max(0, oldest_age)
    if last_age is not None:
        last_age = max(0, last_age)
    if run_age is not None:
        run_age = max(0, run_age)
    # A started run that never recorded completion
    # is interrupted once it is older than any
    # healthy purge takes (track DL); younger than
    # that it is simply in progress. A malformed
    # start stamp counts as interrupted, never as
    # healthy silence.
    interrupted = bool(run_started_at) and (
        run_age is None
        or run_age
        > SIGNING_PURGE_INTERRUPTED_SECONDS)
    in_progress = bool(run_started_at) \
        and not interrupted
    retries_exhausted = interrupted and (
        run_retries >= SIGNING_PURGE_MAX_RETRIES)
    # Stuck also when the oldest expired secret
    # already predates the last completed purge
    # (track DJ review): that run should have
    # removed it, so waiting out the 36 hours
    # would only hide a failing purge. Five
    # minutes of grace covers a secret expiring
    # while a purge batch was in flight.
    missed_by_purge = bool(expired) and (
        last_age is not None
        and oldest_age is not None
        and oldest_age > last_age + 300)
    stuck = bool(expired) and (
        last_age is None
        or last_age > SIGNING_PURGE_STUCK_SECONDS
        or missed_by_purge
        or degraded_time)
    # Heartbeat staleness is its own degraded
    # state (track DJ review): a dead scheduler
    # is visible before the first secret expires.
    heartbeat_stale = (
        degraded_time
        or (last_age is not None
            and last_age
            > SIGNING_PURGE_STUCK_SECONDS))
    return {
        "active": row["active"] or 0,
        "expired_pending": expired,
        "oldest_expired_until": row["oldest_expired"],
        "oldest_expired_age_seconds": oldest_age,
        "last_purge_at": last_run_at,
        "last_purge_count": last_count,
        "last_purge_age_seconds": last_age,
        "missed_by_purge": missed_by_purge,
        "no_expiry": row["no_expiry"] or 0,
        "degraded_time": degraded_time,
        "heartbeat_stale": heartbeat_stale,
        "stuck": stuck,
        "run_started_at": run_started_at,
        "run_batches": run_batches,
        "run_purged": run_purged,
        "run_retries": run_retries,
        "run_age_seconds": run_age,
        "in_progress": in_progress,
        "interrupted": interrupted,
        "retries_exhausted": retries_exhausted,
        "max_retries": SIGNING_PURGE_MAX_RETRIES,
        "run_progress_at": run_progress_at,
        "last_interrupted_at": last_interrupted_at,
        "last_interrupted_purged":
            last_interrupted_purged,
    }


_SIGNING_TABLE_MISSING = object()


def _signing_row(db_path, dataset_id, moment):
    """The signing row as a dict, None when no secret
    is set, or _SIGNING_TABLE_MISSING on a database
    that predates signing. Reads first; only an
    expired overlap takes the write lock to clear
    and audit itself, so normal deliveries never
    serialize on it (track DC review)."""
    with _connect(db_path) as conn:
        if not _ensure_signing_columns(conn):
            return _SIGNING_TABLE_MISSING
        row = conn.execute(
            "SELECT secret_enc, fingerprint, created_at,"
            " updated_at, previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if (row is None or not row["overlap_until"]
                or row["overlap_until"]
                > moment.isoformat()):
            return dict(row) if row else None
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _purge_expired_overlap(conn, dataset_id, moment)
        row = conn.execute(
            "SELECT secret_enc, fingerprint, created_at,"
            " updated_at, previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
    return dict(row) if row else None


def set_webhook_signing_secret(db_path, dataset_id, raw,
                               actor_user_id=None,
                               overlap_seconds=0,
                               now=None,
                               expected_fingerprint=
                               _SIGNING_ANY):
    """Store a generated secret encrypted. Rotation
    with an overlap window keeps the previous secret
    signing beside the new one until the window ends
    (track DC); without one, rotation replaces the
    old secret at once. A previous secret that cannot
    be decrypted under the current server secret is
    never carried into overlap, because it could not
    sign. Returns the new fingerprint."""
    if overlap_seconds not in SIGNING_OVERLAP_CHOICES:
        raise ValueError("unsupported overlap window")
    fingerprint = signing_secret_fingerprint(raw)
    moment = _signing_moment(now)
    stamp = moment.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_signing_columns(conn)
        prior = conn.execute(
            "SELECT secret_enc, fingerprint"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        existed = prior is not None
        if expected_fingerprint is not _SIGNING_ANY:
            current_fingerprint = (
                prior["fingerprint"] if prior else None)
            if current_fingerprint != expected_fingerprint:
                raise SigningStateChanged(
                    "signing state changed")
        previous_enc = None
        previous_fingerprint = None
        overlap_until = None
        overlap_unusable = False
        if existed and overlap_seconds:
            prior_raw = _decrypt_signing_secret(
                prior["secret_enc"], dataset_id)
            if prior_raw is None:
                overlap_unusable = True
            else:
                previous_enc = _encrypt_signing_secret(
                    prior_raw, dataset_id,
                    slot="previous")
                previous_fingerprint = (
                    prior["fingerprint"])
                overlap_until = (
                    moment + timedelta(
                        seconds=overlap_seconds)
                ).isoformat()
        conn.execute(
            "INSERT INTO webhook_signing_secrets"
            " (dataset_id, secret_enc, fingerprint,"
            "  created_at, updated_at,"
            "  previous_secret_enc,"
            "  previous_fingerprint, overlap_until)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(dataset_id) DO UPDATE SET"
            "  secret_enc = excluded.secret_enc,"
            "  fingerprint = excluded.fingerprint,"
            "  updated_at = excluded.updated_at,"
            "  previous_secret_enc ="
            "   excluded.previous_secret_enc,"
            "  previous_fingerprint ="
            "   excluded.previous_fingerprint,"
            "  overlap_until = excluded.overlap_until",
            (dataset_id,
             _encrypt_signing_secret(raw, dataset_id),
             fingerprint, stamp, stamp, previous_enc,
             previous_fingerprint, overlap_until),
        )
        _audit(
            conn,
            "webhook_signing_rotated" if existed
            else "webhook_signing_created",
            "Webhook signing secret "
            + ("rotated" if existed else "created"),
            actor_user_id=actor_user_id,
            dataset_id=dataset_id,
            old_fingerprint=(
                prior["fingerprint"] if prior else None),
            new_fingerprint=fingerprint,
            overlap_seconds=(
                overlap_seconds if overlap_until else 0),
            overlap_unusable=overlap_unusable,
        )
        if overlap_until:
            _audit(
                conn, "webhook_signing_overlap_started",
                "Webhook signing overlap started; the "
                "previous secret keeps signing until "
                "the window ends",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                previous_fingerprint=previous_fingerprint,
                new_fingerprint=fingerprint,
                overlap_until=overlap_until,
                overlap_seconds=overlap_seconds,
            )
    return fingerprint


def get_webhook_signing_secret(db_path, dataset_id):
    """The current raw secret for signing, or None
    when unset or undecryptable under the current
    app secret."""
    secrets = get_webhook_signing_secrets(
        db_path, dataset_id)
    return secrets[0] if secrets else None


def get_webhook_signing_secrets(db_path, dataset_id,
                                now=None):
    """Raw secrets that must sign the next delivery:
    the current secret, plus the previous one while
    its overlap window runs (track DC). Empty when
    signing is off or when any active secret cannot
    be decrypted, so callers fail closed instead of
    silently signing with fewer secrets than the
    receiver was told to expect."""
    moment = _signing_moment(now)
    row = _signing_row(db_path, dataset_id, moment)
    if row is _SIGNING_TABLE_MISSING:
        return []
    if row is None:
        return []
    current = _decrypt_signing_secret(
        row["secret_enc"], dataset_id)
    if current is None:
        return []
    secrets = [current]
    if (row["previous_secret_enc"]
            and row["overlap_until"]
            and row["overlap_until"] > moment.isoformat()):
        previous = _decrypt_signing_secret(
            row["previous_secret_enc"], dataset_id,
            slot="previous")
        if previous is None:
            return []
        secrets.append(previous)
    return secrets


def webhook_signing_status(db_path, dataset_id,
                           now=None):
    """Fingerprints, dates, and overlap state for
    display, never a secret. usable is False when
    an active secret cannot be decrypted under the
    current app secret."""
    moment = _signing_moment(now)
    row = _signing_row(db_path, dataset_id, moment)
    if row is _SIGNING_TABLE_MISSING:
        return None
    if row is None:
        return None
    overlap_active = bool(
        row["previous_secret_enc"]
        and row["overlap_until"]
        and row["overlap_until"] > moment.isoformat())
    usable = _decrypt_signing_secret(
        row["secret_enc"], dataset_id) is not None
    if usable and overlap_active:
        usable = _decrypt_signing_secret(
            row["previous_secret_enc"],
            dataset_id, slot="previous") is not None
    return {
        "fingerprint": row["fingerprint"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "usable": usable,
        "previous_fingerprint": (
            row["previous_fingerprint"]
            if overlap_active else None),
        "overlap_until": (
            row["overlap_until"]
            if overlap_active else None),
        "overlap_active": overlap_active,
    }


def end_webhook_signing_overlap(db_path, dataset_id,
                                actor_user_id=None,
                                now=None,
                                expected_overlap_until=
                                _SIGNING_ANY):
    """End a rotation overlap early (track DC): the
    previous secret stops signing at once. Audited
    with both fingerprints and the scheduled end.
    Returns True when an active overlap ended."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _ensure_signing_columns(conn):
            return False
        _purge_expired_overlap(conn, dataset_id, moment)
        row = conn.execute(
            "SELECT fingerprint, previous_fingerprint,"
            " overlap_until FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if (row is None or not row["overlap_until"]
                or row["overlap_until"]
                <= moment.isoformat()):
            return False
        if (expected_overlap_until is not _SIGNING_ANY
                and row["overlap_until"]
                != expected_overlap_until):
            raise SigningStateChanged(
                "signing state changed")
        cur = conn.execute(
            "UPDATE webhook_signing_secrets SET"
            " previous_secret_enc = NULL,"
            " previous_fingerprint = NULL,"
            " overlap_until = NULL"
            " WHERE dataset_id = ?"
            " AND overlap_until = ?",
            (dataset_id, row["overlap_until"]))
        if cur.rowcount:
            _audit(
                conn, "webhook_signing_overlap_ended",
                "Webhook signing overlap ended early; "
                "the previous secret stops signing",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                previous_fingerprint=(
                    row["previous_fingerprint"]),
                new_fingerprint=row["fingerprint"],
                overlap_until=row["overlap_until"],
            )
        return cur.rowcount > 0


def revoke_webhook_signing_secret(db_path, dataset_id,
                                  actor_user_id=None,
                                  expected_fingerprint=
                                  _SIGNING_ANY):
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_signing_columns(conn)
        prior = conn.execute(
            "SELECT fingerprint, previous_fingerprint,"
            " overlap_until FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if expected_fingerprint is not _SIGNING_ANY:
            current_fingerprint = (
                prior["fingerprint"] if prior else None)
            if current_fingerprint != expected_fingerprint:
                raise SigningStateChanged(
                    "signing state changed")
        cur = conn.execute(
            "DELETE FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        )
        if cur.rowcount:
            _audit(
                conn, "webhook_signing_revoked",
                "Webhook signing secret revoked",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                old_fingerprint=(
                    prior["fingerprint"]
                    if prior else None),
                previous_fingerprint=(
                    prior["previous_fingerprint"]
                    if prior else None),
                had_overlap=bool(
                    prior and prior["overlap_until"]),
            )
        return cur.rowcount > 0

