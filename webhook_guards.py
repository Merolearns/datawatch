"""Webhook delivery guards: fair queue, circuit breaker, hourly caps.

Extracted verbatim from monitor.py (track ET). monitor re-exports every
name here, so existing callers are unchanged. Patch targets for tests
are this module, where the code now lives; admission patching belongs
to webhook_admission (track PD), where that code now lives.
"""

import sqlite3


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


# Track PD webhook guards split: admission lives in a
# leaf module; re-exported here so every existing caller
# is unchanged. The leaf imports the breaker and hourly
# modules directly and shares their lock and counters.
import webhook_admission as _webhook_admission_module

_webhook_admit = _webhook_admission_module._webhook_admit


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

