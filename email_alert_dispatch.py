"""Email alert dispatch, extracted from monitor (track PA).

This leaf is the canonical patch target for the dispatch body.
It resolves the mailer, store, and engine modules directly; those
are the same module objects monitor holds, so patching attributes
on them (mailer.dispatch, mailer.is_enabled, store helpers) still
reaches dispatch exactly as before the split. monitor re-exports
dispatch_email_alert identically, and monitor's wrappers pass the
monitor global at call time, so patching
monitor.dispatch_email_alert still reaches evaluation.

One seam narrowed in the split, pinned by the PA tests: rebinding
monitor.mailer, monitor.store, monitor.engine, or monitor.logger
to a replacement object no longer reaches dispatch, because the
leaf holds its own references to the same module objects.
Attribute patching on those modules is unaffected.

The logger name stays "monitor" on purpose: log records from this
path carried that name before the split and keep it.
"""

import logging

import engine
import mailer
import store

logger = logging.getLogger("monitor")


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
