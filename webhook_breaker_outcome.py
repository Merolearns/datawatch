"""Webhook circuit breaker outcome recording.

Extracted verbatim from webhook_breaker.py (track KT):
failure counting with decay, half-open probe generation
checks, and reopening after a failed probe.
webhook_breaker re-exports every name here, so existing
callers are unchanged; the outcome recording body now
lives in webhook_breaker_outcome_record (track RQ) and
is re-exported below; patch that module for the outcome
body. The breaker constants, the in-process mirror state,
the mirror fallback, and the post-outcome mirror sync
live in webhook_breaker_mirror (track PV) and are
re-exported below; patch that module for the mirror
path. The mirror dicts are the same objects
webhook_breaker, webhook_guards, and monitor re-export.
The shared guard lock comes from webhook_hourly, so
breaker mirror state and hourly counters stay under one
lock.
"""

import logging

from webhook_breaker_probe import (  # noqa: F401
    _circuit_conn, _webhook_probe_until)
from webhook_hourly import _webhook_guard_lock  # noqa: F401

logger = logging.getLogger("webhook_guards")


# Track PV webhook breaker split: the breaker constants,
# the in-process mirror state, the mirror fallback, and
# the post-outcome mirror sync live in a leaf module;
# re-exported here so every existing caller is unchanged.
# The mirror dicts are the same objects in both modules.
import webhook_breaker_mirror as _webhook_breaker_mirror_module

WEBHOOK_CIRCUIT_FAILURES = (
    _webhook_breaker_mirror_module.WEBHOOK_CIRCUIT_FAILURES)
WEBHOOK_CIRCUIT_OPEN_SECONDS = (
    _webhook_breaker_mirror_module.WEBHOOK_CIRCUIT_OPEN_SECONDS)
WEBHOOK_CIRCUIT_DECAY_SECONDS = (
    _webhook_breaker_mirror_module.WEBHOOK_CIRCUIT_DECAY_SECONDS)
_webhook_failures = _webhook_breaker_mirror_module._webhook_failures
_webhook_open_until = (
    _webhook_breaker_mirror_module._webhook_open_until)
_webhook_circuit_dbs = (
    _webhook_breaker_mirror_module._webhook_circuit_dbs)
_note_outcome_mirror = (
    _webhook_breaker_mirror_module._note_outcome_mirror)
_sync_outcome_mirror = (
    _webhook_breaker_mirror_module._sync_outcome_mirror)


# Track RQ webhook breaker split: the outcome recording
# body lives in a leaf module; re-exported here so every
# existing caller is unchanged. The leaf binds the same
# constants, mirror state, and mirror helpers from their
# canonical homes, so behavior is unchanged.
from webhook_breaker_outcome_record import (  # noqa: F401
    _note_webhook_outcome)
