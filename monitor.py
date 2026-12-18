"""Shared run execution and the scheduled-monitoring loop.

The manual route and the scheduler both run checks through execute_run, so a
re-check behaves exactly like a manual run.
"""

import logging
import threading  # noqa: F401  (monitor.threading patch seam)
import time  # noqa: F401  (monitor.time patch seam)

import alerts as _alerts_module
import scheduler as _scheduler_module
import engine
import mailer
import store
import webhook_delivery as _webhook_delivery_module
import run_execution as _run_execution_module
import webhook_guards as _webhook_guards_module

logger = logging.getLogger(__name__)


# Track ET monitor split: webhook guards live in a leaf module;
# re-exported here so every existing caller is unchanged.
WEBHOOK_CIRCUIT_DECAY_SECONDS = _webhook_guards_module.WEBHOOK_CIRCUIT_DECAY_SECONDS
WEBHOOK_CIRCUIT_FAILURES = _webhook_guards_module.WEBHOOK_CIRCUIT_FAILURES
WEBHOOK_CIRCUIT_OPEN_SECONDS = _webhook_guards_module.WEBHOOK_CIRCUIT_OPEN_SECONDS
WEBHOOK_CIRCUIT_PROBE_SECONDS = _webhook_guards_module.WEBHOOK_CIRCUIT_PROBE_SECONDS
WEBHOOK_DATASET_HOURLY_CAP = _webhook_guards_module.WEBHOOK_DATASET_HOURLY_CAP
WEBHOOK_DATASET_INFLIGHT_CAP = _webhook_guards_module.WEBHOOK_DATASET_INFLIGHT_CAP
WEBHOOK_DATASET_QUEUE_CAP = _webhook_guards_module.WEBHOOK_DATASET_QUEUE_CAP
WEBHOOK_GLOBAL_HOURLY_CAP = _webhook_guards_module.WEBHOOK_GLOBAL_HOURLY_CAP
WEBHOOK_HOST_HOURLY_CAP = _webhook_guards_module.WEBHOOK_HOST_HOURLY_CAP
WEBHOOK_QUEUE_MAX = _webhook_guards_module.WEBHOOK_QUEUE_MAX
_FairWebhookQueue = _webhook_guards_module._FairWebhookQueue
_circuit_conn = _webhook_guards_module._circuit_conn
_circuit_state_persisted = _webhook_guards_module._circuit_state_persisted
_claim_probe_persisted = _webhook_guards_module._claim_probe_persisted
_ensure_backfill_meta = _webhook_guards_module._ensure_backfill_meta
_hourly_guard_conn = _webhook_guards_module._hourly_guard_conn
_hourly_reserve_persisted = _webhook_guards_module._hourly_reserve_persisted
_hourly_scopes = _webhook_guards_module._hourly_scopes
_note_webhook_outcome = _webhook_guards_module._note_webhook_outcome
_release_probe_persisted = _webhook_guards_module._release_probe_persisted
_renew_probe_claim = _webhook_guards_module._renew_probe_claim
_reset_webhook_guards = _webhook_guards_module._reset_webhook_guards
_webhook_admit = _webhook_guards_module._webhook_admit
_webhook_circuit_dbs = _webhook_guards_module._webhook_circuit_dbs
_webhook_failures = _webhook_guards_module._webhook_failures
_webhook_global_hits = _webhook_guards_module._webhook_global_hits
_webhook_guard_lock = _webhook_guards_module._webhook_guard_lock
_webhook_hits = _webhook_guards_module._webhook_hits
_webhook_host_hits = _webhook_guards_module._webhook_host_hits
_webhook_open_until = _webhook_guards_module._webhook_open_until
_webhook_pending_backfill = _webhook_guards_module._webhook_pending_backfill
_webhook_probe_until = _webhook_guards_module._webhook_probe_until
_webhook_queue = _webhook_guards_module._webhook_queue
last_webhook_backfill = _webhook_guards_module.last_webhook_backfill
reset_webhook_circuit = _webhook_guards_module.reset_webhook_circuit
webhook_backfill_history = _webhook_guards_module.webhook_backfill_history
webhook_circuit_probe_until = _webhook_guards_module.webhook_circuit_probe_until
webhook_circuit_resume = _webhook_guards_module.webhook_circuit_resume

# Track GA monitor split: webhook delivery lives in a leaf module;
# re-exported here so every existing caller is unchanged. The
# resolver keeps patching monitor._deliver_webhook effective on the
# sync, queued-worker, and test-send paths.
public_origin = _webhook_delivery_module.public_origin
_slack_text = _webhook_delivery_module._slack_text
webhook_payload = _webhook_delivery_module.webhook_payload
webhook_signature_headers = (
    _webhook_delivery_module.webhook_signature_headers)
_signing_secret_for = _webhook_delivery_module._signing_secret_for
_deliver_webhook = _webhook_delivery_module._deliver_webhook
_record_delivery = _webhook_delivery_module._record_delivery
_execute_webhook_job = _webhook_delivery_module._execute_webhook_job
drain_job_queue = _webhook_delivery_module.drain_job_queue
_webhook_worker = _webhook_delivery_module._webhook_worker
dispatch_webhook = _webhook_delivery_module.dispatch_webhook
webhook_test_payload = _webhook_delivery_module.webhook_test_payload
send_test_webhook = _webhook_delivery_module.send_test_webhook
_webhook_workers = _webhook_delivery_module._webhook_workers
_webhook_lock = _webhook_delivery_module._webhook_lock
_webhook_delivery_module.deliver_resolver = (
    lambda: globals()["_deliver_webhook"])
_webhook_delivery_module.fetch_resolver = (
    lambda: globals()["run_due_checks"])

# Track GE monitor split: run execution and fetched-file handling
# live in a leaf module; re-exported here so every existing caller
# is unchanged. Resolvers keep patching monitor.evaluate_alerts,
# monitor.dispatch_ack_backfill_alerts, and
# monitor.dispatch_transition_completions effective on the run path.
URL_FILENAME = _run_execution_module.URL_FILENAME
URL_XLSX_FILENAME = _run_execution_module.URL_XLSX_FILENAME
URL_JSON_FILENAME = _run_execution_module.URL_JSON_FILENAME
URL_NDJSON_FILENAME = _run_execution_module.URL_NDJSON_FILENAME
_fetch_slots = _run_execution_module._fetch_slots
_fetch_accounts = _run_execution_module._fetch_accounts
_fetch_lock = _run_execution_module._fetch_lock
fetch_slot = _run_execution_module.fetch_slot
fetched_file = _run_execution_module.fetched_file
execute_run = _run_execution_module.execute_run
_after_delivery = _run_execution_module._after_delivery
_purge_run_sources = _run_execution_module._purge_run_sources
_run_execution_module.evaluate_alerts_resolver = (
    lambda: globals()["evaluate_alerts"])
_run_execution_module.dispatch_ack_backfill_alerts_resolver = (
    lambda: globals()["dispatch_ack_backfill_alerts"])
_run_execution_module.dispatch_transition_completions_resolver = (
    lambda: globals()["dispatch_transition_completions"])

# Track EV monitor split: alert evaluation lives in a leaf module.
# Private helpers re-export identically; public wrappers keep the
# original signatures and pass monitor's current dispatchers, so
# patching monitor.dispatch_webhook or dispatch_email_alert still
# reaches evaluation exactly as before the split.
_guard_sentence = _alerts_module._guard_sentence
_row_count_alert = _alerts_module._row_count_alert


def evaluate_alerts(db_path, dataset, result, run_id):
    return _alerts_module.evaluate_alerts(
        db_path, dataset, result, run_id,
        dispatch_webhook, dispatch_email_alert,
    )


def evaluate_freshness(db_path, now=None):
    return _alerts_module.evaluate_freshness(
        db_path, now,
        dispatch_webhook=dispatch_webhook,
        dispatch_email_alert=dispatch_email_alert,
    )


def dispatch_ack_backfill_alerts(
    db_path, dataset, backfilled, run_id
):
    return _alerts_module.dispatch_ack_backfill_alerts(
        db_path, dataset, backfilled, run_id,
        dispatch_webhook, dispatch_email_alert,
    )


def _dispatch_ack_lifecycle_alert(
    db_path, ack, rule, message, dedupe_key
):
    return _alerts_module._dispatch_ack_lifecycle_alert(
        db_path, ack, rule, message, dedupe_key,
        dispatch_webhook, dispatch_email_alert,
    )


def evaluate_acknowledgement_alerts(db_path, now=None):
    return _alerts_module.evaluate_acknowledgement_alerts(
        db_path, now,
        dispatch_webhook=dispatch_webhook,
        dispatch_email_alert=dispatch_email_alert,
    )


def dispatch_transition_completions(db_path, completed):
    """Alert once per finished rename transition. Messages carry
    no group values, matching the audit log."""
    created = []
    for done in completed or []:
        if done["blocked"]:
            message = (
                "A group rename transition finished, but the old "
                "expected group name could not drop automatically "
                "because the contract would no longer validate. "
                "Edit the expected list on the dataset page."
            )
        elif done["dropped"]:
            message = (
                "A group rename transition finished: the old "
                "expected group name was dropped, so deliveries "
                "must use the new name from now on."
            )
        else:
            continue
        alert_id = store.create_alert(
            db_path,
            done["dataset_id"],
            None,
            "group_rename_transition_completed",
            message,
            dedupe_key=f"group-rename-transition:{done['id']}",
        )
        if alert_id is None:
            continue
        alert = {
            "id": alert_id,
            "dataset_id": done["dataset_id"],
            "run_id": None,
            "rule": "group_rename_transition_completed",
            "message": message,
            "acknowledged": 0,
        }
        created.append(alert)
        dataset = {
            "id": done["dataset_id"],
            "name": done["dataset_name"],
        }
        dispatch_webhook(db_path, dataset, alert)
        dispatch_email_alert(db_path, dataset, alert)
    return created


def evaluate_group_rename_transitions(db_path, now=None):
    """Finish day-based rename transitions whose span ended."""
    completed = store.expire_group_rename_transitions(db_path, now=now)
    return dispatch_transition_completions(db_path, completed)


def dispatch_email_alert(db_path, dataset, alert, run=None):
    """Email a new alert to the verified owner address when the dataset
    opted in. Never raises; no-ops until a real mail transport is
    configured (see mailer.py). Dedupe matches in-app alerts: only
    newly created alerts reach here, freshness alerts are deduped by
    their dedupe_key before dispatch, and claim_alert_email allows
    exactly one send attempt per alert."""
    try:
        if not mailer.is_enabled():
            return None
        target = store.get_alert_email_target(db_path, dataset["id"])
        if not target:
            return None
        if not store.claim_alert_email(db_path, alert.get("id")):
            return None
        lines = [
            f"DataWatch alert for {dataset['name']}:",
            "",
            alert["message"],
        ]
        if run:
            lines += [
                "",
                f"Score: {run['score']}",
                f"Errors: {run['errors']}",
                f"Rows: {run['total_rows']}",
            ]
            sentence = engine.guard_disclosure(
                run.get("acknowledgement_excess_detail")
            )
            if sentence:
                lines += ["", sentence]
            origin = mailer.configured_origin()
            if origin:
                lines += ["", f"Report: {origin}/runs/{run['id']}"]
        lines += [
            "",
            "You get these because email alerts are on for this dataset.",
            "Turn them off on the dataset page in DataWatch.",
        ]
        queued = mailer.dispatch(
            target,
            f"DataWatch alert: {dataset['name']}",
            "\n".join(lines),
            kind="alert",
        )
        if not queued:
            store.release_alert_email(db_path, alert.get("id"))
        return queued
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=email_alert_dispatch_error error_type=%s", type(exc).__name__
        )
        return None


# Track EY monitor split: scheduler and housekeeping purges live in
# a leaf module. Private helpers re-export identically; public
# wrappers keep the original signatures and pass monitor's current
# functions, so patching monitor.evaluate_freshness still reaches
# the scheduler exactly as before the split.
_add_minutes = _scheduler_module._add_minutes
_retention_cleanup = _scheduler_module._retention_cleanup
purge_support_drafts = _scheduler_module.purge_support_drafts
purge_expired_signing_overlaps = (
    _scheduler_module.purge_expired_signing_overlaps)
retry_interrupted_signing_purge = (
    _scheduler_module.retry_interrupted_signing_purge)
purge_ops_reauth_failures = (
    _scheduler_module.purge_ops_reauth_failures)
purge_previous_secret_sightings = (
    _scheduler_module.purge_previous_secret_sightings)
def evaluate_previous_secret_alert(db_path, now=None, **kwargs):
    return _scheduler_module.evaluate_previous_secret_alert(
        db_path, now=now, _slack_text=_slack_text,
        _deliver_webhook=_deliver_webhook, **kwargs)


def run_due_checks(db_path, now=None, only_dataset_id=None):
    return _scheduler_module.run_due_checks(
        db_path, now=now, only_dataset_id=only_dataset_id,
        execute_run=execute_run, fetch_slot=fetch_slot,
        fetched_file=fetched_file)


def start_scheduler(db_path, interval_seconds=60):
    # Lambdas resolve monitor globals on every tick, so patching
    # monitor.evaluate_freshness or monitor.run_due_checks after
    # the thread starts still reaches the loop, as before.
    return _scheduler_module.start_scheduler(
        db_path, interval_seconds=interval_seconds,
        evaluate_freshness=lambda *a, **k: evaluate_freshness(
            *a, **k),
        evaluate_acknowledgement_alerts=lambda *a, **k: (
            evaluate_acknowledgement_alerts(*a, **k)),
        evaluate_group_rename_transitions=lambda *a, **k: (
            evaluate_group_rename_transitions(*a, **k)),
        drain_job_queue=lambda *a, **k: drain_job_queue(
            *a, **k),
        run_due_checks=lambda *a, **k: run_due_checks(*a, **k),
        evaluate_previous_secret_alert=lambda *a, **k:
            evaluate_previous_secret_alert(*a, **k))
