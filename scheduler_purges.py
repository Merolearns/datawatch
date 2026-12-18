"""Scheduled housekeeping purges.

Extracted from scheduler.py (track IB). The scheduler loop and
monitor re-export these names identically; patch
scheduler_purges.<name> to reach the purge implementations and
the retry helper's internal call.
"""

import logging
import os

import store

logger = logging.getLogger("monitor")


def purge_support_drafts(db_path):
    """Delete expired support drafts, logging count only.

    Track BQ: discarded versions past their undo window and
    live versions past their expiry used to linger until the
    next admin page load. The scheduler now purges daily.
    """
    import pilot

    count = pilot.purge_expired_drafts(db_path)
    if count:
        logger.info(
            "event=support_draft_purge count=%s", count)
    return count


def purge_expired_signing_overlaps(db_path, now=None,
                                   retry=False):
    """Daily overlap purge (track DF): previous
    signing secrets past their overlap window are
    removed on schedule instead of lingering
    encrypted on dormant datasets until the next
    signing access, logging the count only. Each
    purge is audited once in the store."""
    count = store.purge_expired_signing_overlaps(
        db_path, now=now, retry=retry)
    if count:
        logger.info(
            "event=signing_overlap_purge count=%s",
            count)
    return count


def retry_interrupted_signing_purge(db_path,
                                    now=None):
    """Hourly resume of an interrupted overlap
    purge (track DL). A purge that crashed after
    some batches committed leaves a partial
    record; instead of waiting for the next daily
    run, the scheduler retries it within the
    hour, at most SIGNING_PURGE_MAX_RETRIES times,
    so a purge that crashes every time cannot
    spin forever. Returns the count purged by the
    retry, or 0 when there is nothing to resume
    or the retry bound is used up."""
    status = store.signing_overlap_purge_status(
        db_path, now=now)
    if not status or not status["interrupted"]:
        return 0
    if status["retries_exhausted"]:
        logger.warning(
            "event=signing_overlap_purge_retry_"
            "exhausted retries=%s",
            status["run_retries"])
        return 0
    logger.warning(
        "event=signing_overlap_purge_retry"
        " attempt=%s batches=%s purged=%s",
        status["run_retries"] + 1,
        status["run_batches"], status["run_purged"])
    return purge_expired_signing_overlaps(
        db_path, now=now, retry=True)


def purge_ops_reauth_failures(db_path, now=None):
    """Hourly limiter housekeeping (tracks CA, CC):
    expired re-auth failure rows are deleted and stale
    reservations settled on schedule instead of
    lingering until the next password check, logging
    the count only."""
    count = store.purge_ops_reauth_failures(
        db_path, now=now)
    if count:
        logger.info(
            "event=ops_reauth_purge count=%s", count)
    return count


def purge_previous_secret_sightings(
        db_path, now=None, environ=None):
    """Daily sighting retention (track BR): rows for
    secrets no longer configured are purged after ninety
    days, logging the count only. Configured current and
    previous secrets keep their rows."""
    env = os.environ if environ is None else environ
    configured = [
        env.get("DATAWATCH_SECRET", ""),
        env.get("DATAWATCH_SECRET_PREVIOUS", "")]
    if configured[1]:
        # Stamp last_seen while configured, so retention
        # runs from the last configured day even if no
        # form token was verified that day.
        store.record_previous_secret_sighting(
            db_path, configured[1],
            env.get("DATAWATCH_SECRET_PREVIOUS_KEY_ID", "")
            or store.DEFAULT_PREVIOUS_KEY_ID, now=now)
    count = store.purge_stale_previous_secret_sightings(
        db_path, configured, now=now)
    if count:
        logger.info(
            "event=previous_secret_sighting_purge "
            "count=%s", count)
    return count
