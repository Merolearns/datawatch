"""Webhook delivery guards: fair queue, circuit breaker, hourly caps.

Extracted verbatim from monitor.py (track ET). monitor re-exports every
name here, so existing callers are unchanged. Patch targets for tests
are this module, where the code now lives.
"""

import collections
import sqlite3
import time
from urllib.parse import urlsplit


# Track GN webhook guards split: the fair queue lives in a
# leaf module; re-exported here so every existing caller is
# unchanged.
import webhook_queue as _webhook_queue_module

WEBHOOK_QUEUE_MAX = _webhook_queue_module.WEBHOOK_QUEUE_MAX
WEBHOOK_DATASET_QUEUE_CAP = (
    _webhook_queue_module.WEBHOOK_DATASET_QUEUE_CAP)
WEBHOOK_DATASET_INFLIGHT_CAP = (
    _webhook_queue_module.WEBHOOK_DATASET_INFLIGHT_CAP)
_FairWebhookQueue = _webhook_queue_module._FairWebhookQueue
_webhook_queue = _webhook_queue_module._webhook_queue

# Track GT webhook guards split: hourly caps and backfill
# bookkeeping live in a leaf module; re-exported here so
# every existing caller is unchanged. The shared guard
# lock and counters are the same objects in both modules.
import webhook_hourly as _webhook_hourly_module

WEBHOOK_DATASET_HOURLY_CAP = (
    _webhook_hourly_module.WEBHOOK_DATASET_HOURLY_CAP)
WEBHOOK_GLOBAL_HOURLY_CAP = (
    _webhook_hourly_module.WEBHOOK_GLOBAL_HOURLY_CAP)
WEBHOOK_HOST_HOURLY_CAP = (
    _webhook_hourly_module.WEBHOOK_HOST_HOURLY_CAP)
_webhook_guard_lock = _webhook_hourly_module._webhook_guard_lock
_webhook_hits = _webhook_hourly_module._webhook_hits
_webhook_global_hits = _webhook_hourly_module._webhook_global_hits
_webhook_host_hits = _webhook_hourly_module._webhook_host_hits
_webhook_pending_backfill = (
    _webhook_hourly_module._webhook_pending_backfill)
_hourly_guard_conn = _webhook_hourly_module._hourly_guard_conn
_hourly_scopes = _webhook_hourly_module._hourly_scopes
_hourly_reserve_persisted = (
    _webhook_hourly_module._hourly_reserve_persisted)
_ensure_backfill_meta = _webhook_hourly_module._ensure_backfill_meta
last_webhook_backfill = _webhook_hourly_module.last_webhook_backfill
webhook_backfill_history = (
    _webhook_hourly_module.webhook_backfill_history)


# Track HK webhook guards split: the circuit breaker and
# half-open probe live in a leaf module; re-exported here
# so every existing caller is unchanged. Admission and
# the test reset below read breaker state and helpers
# through the leaf module, so patches there bite.
import webhook_breaker as _webhook_breaker_module

WEBHOOK_CIRCUIT_FAILURES = (
    _webhook_breaker_module.WEBHOOK_CIRCUIT_FAILURES)
WEBHOOK_CIRCUIT_OPEN_SECONDS = (
    _webhook_breaker_module.WEBHOOK_CIRCUIT_OPEN_SECONDS)
WEBHOOK_CIRCUIT_DECAY_SECONDS = (
    _webhook_breaker_module.WEBHOOK_CIRCUIT_DECAY_SECONDS)
WEBHOOK_CIRCUIT_PROBE_SECONDS = (
    _webhook_breaker_module.WEBHOOK_CIRCUIT_PROBE_SECONDS)
_webhook_failures = _webhook_breaker_module._webhook_failures
_webhook_open_until = _webhook_breaker_module._webhook_open_until
_webhook_probe_until = _webhook_breaker_module._webhook_probe_until
_webhook_circuit_dbs = _webhook_breaker_module._webhook_circuit_dbs
_circuit_conn = _webhook_breaker_module._circuit_conn
_circuit_state_persisted = (
    _webhook_breaker_module._circuit_state_persisted)
_claim_probe_persisted = (
    _webhook_breaker_module._claim_probe_persisted)
_release_probe_persisted = (
    _webhook_breaker_module._release_probe_persisted)
_renew_probe_claim = _webhook_breaker_module._renew_probe_claim
_note_webhook_outcome = (
    _webhook_breaker_module._note_webhook_outcome)
webhook_circuit_resume = (
    _webhook_breaker_module.webhook_circuit_resume)
webhook_circuit_probe_until = (
    _webhook_breaker_module.webhook_circuit_probe_until)
reset_webhook_circuit = (
    _webhook_breaker_module.reset_webhook_circuit)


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
        state = _webhook_breaker_module._circuit_state_persisted(db_path, dataset_id)
        wall = time.time()
        if state is not None:
            open_until, probe_until = state
            # Mirror/database handover (track CN review):
            # a probe or pause claimed in the mirror
            # during an outage still binds admissions
            # after recovery, and persisted state is
            # mirrored so a later outage is not blind.
            with _webhook_guard_lock:
                mirror_open = _webhook_breaker_module._webhook_open_until.get(
                    key, 0.0)
                mirror_probe = _webhook_breaker_module._webhook_probe_until.get(
                    key, 0.0)
                if open_until > wall:
                    _webhook_breaker_module._webhook_open_until[key] = (
                        now + (open_until - wall))
                if probe_until > wall:
                    _webhook_breaker_module._webhook_probe_until[key] = (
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
                    probe_claim = _webhook_breaker_module._claim_probe_persisted(
                        db_path, dataset_id)
                    if probe_claim is None:
                        return ("circuit_probe", None)
                    with _webhook_guard_lock:
                        _webhook_breaker_module._webhook_probe_until[key] = (
                            now
                            + _webhook_breaker_module.WEBHOOK_CIRCUIT_PROBE_SECONDS)
                else:
                    # Expired pause exists only in the
                    # mirror (database was down when it
                    # opened): claim the probe there.
                    with _webhook_guard_lock:
                        _webhook_breaker_module._webhook_probe_until[key] = (
                            now
                            + _webhook_breaker_module.WEBHOOK_CIRCUIT_PROBE_SECONDS)
                    probe_mirror = True
        else:
            with _webhook_guard_lock:
                open_until = _webhook_breaker_module._webhook_open_until.get(
                    key, 0.0)
                if now < open_until:
                    return ("circuit_open", None)
                if open_until > 0:
                    if now < _webhook_breaker_module._webhook_probe_until.get(
                            key, 0.0):
                        return ("circuit_probe", None)
                    _webhook_breaker_module._webhook_probe_until[key] = (
                        now + _webhook_breaker_module.WEBHOOK_CIRCUIT_PROBE_SECONDS)
                    probe_mirror = True
    with _webhook_guard_lock:
        _webhook_breaker_module._webhook_circuit_dbs.add(str(db_path))
    reserved = _webhook_hourly_module._hourly_reserve_persisted(
        db_path, dataset_id, host)
    if isinstance(reserved, str):
        if probe_claim is not None:
            _webhook_breaker_module._release_probe_persisted(
                db_path, dataset_id, probe_claim)
        with _webhook_guard_lock:
            _webhook_breaker_module._webhook_probe_until.pop(key, None)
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
            if len(hits) >= _webhook_hourly_module.WEBHOOK_DATASET_HOURLY_CAP:
                capped = "dataset_capped"
            elif host and len(host_hits) >= \
                    _webhook_hourly_module.WEBHOOK_HOST_HOURLY_CAP:
                capped = "host_capped"
            elif len(global_hits) >= \
                    _webhook_hourly_module.WEBHOOK_GLOBAL_HOURLY_CAP:
                capped = "global_capped"
            if capped:
                _webhook_breaker_module._webhook_probe_until.pop(key, None)
                if probe_claim is not None:
                    _webhook_breaker_module._release_probe_persisted(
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
                     _webhook_breaker_module._webhook_probe_until.get(key, 0.0))
        return (None, claim)


def _reset_webhook_guards():
    """Test hook: clear cap and circuit state between cases."""
    with _webhook_guard_lock:
        _webhook_hits.clear()
        _webhook_global_hits.clear()
        _webhook_host_hits.clear()
        _webhook_breaker_module._webhook_failures.clear()
        _webhook_breaker_module._webhook_open_until.clear()
        _webhook_breaker_module._webhook_probe_until.clear()
        _webhook_pending_backfill.clear()
        dbs = list(_webhook_breaker_module._webhook_circuit_dbs)
        _webhook_breaker_module._webhook_circuit_dbs.clear()
    for db_path in dbs:
        try:
            conn = _webhook_breaker_module._circuit_conn(db_path)
            try:
                conn.execute("DELETE FROM webhook_circuit")
                conn.commit()
            finally:
                conn.close()
            conn = _webhook_hourly_module._hourly_guard_conn(db_path)
            try:
                conn.execute(
                    "DELETE FROM webhook_hourly_guard")
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass

