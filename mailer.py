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

import logging

import mail_send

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

from mail_caps import (  # noqa: F401  (re-exported)
    DEFAULT_DAILY_CAP,
    RECIPIENT_DAILY_CAP,
    _count,
    _counters,
    _counters_lock,
    _guard_blocked,
    _persistent_reserve,
    _pools,
    _reserve_send,
    _reset_send_guards,
    counters,
    daily_cap,
    pool_usage,
    usage,
)

from mail_config import (  # noqa: F401  (re-exported)
    _EMAIL_RE,
    _recipient_domain,
    configured_origin,
    is_enabled,
    normalize_email,
    transport_name,
)

from mail_probe_key import (  # noqa: F401  (re-exported)
    _EPHEMERAL_IDEMPOTENCY_SALT,
    _probe_idempotency_key,
)

from mail_dispatch import (  # noqa: F401  (re-exported)
    _queue,
    _worker,
    _workers,
    _workers_lock,
)
from mail_dispatch import dispatch as _dispatch

logger = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
SEND_TIMEOUT_SECONDS = 10


def _post_json(url, payload, headers, timeout):
    """POST JSON, return the HTTP status. Split out so tests can fake
    the HTTP layer without any network or account.

    The body lives in mail_send (track PL); this wrapper delegates
    through that module's object, so patching mail_send.post_json
    intercepts it. Patching mailer._post_json replaces the poster
    entirely, and send_now below receives this module's current
    _post_json at call time, so that seam keeps governing sends.
    """
    return mail_send.post_json(url, payload, headers, timeout)


def send_now(to, subject, text, *, kind="mail"):
    """Attempt one delivery. Returns True only if a real transport
    accepted it. Never raises; never logs the address, subject, body,
    token, or API key.

    The body lives in mail_send (track PL). This wrapper passes this
    module's current globals at call time, so the established patch
    seams (mailer._post_json, mailer._reserve_send,
    mailer._record_outcome, mailer._count, mailer.transport_name, and
    the rest of the collaborators below) keep governing the send
    exactly as before the split. Patching mailer.send_now replaces
    this entry as before; patch mail_send.send_now for the body.
    """
    return mail_send.send_now(
        to, subject, text, kind=kind,
        transport_name=transport_name,
        _recipient_domain=_recipient_domain,
        _count=_count,
        _reserve_send=_reserve_send,
        _record_outcome=_record_outcome,
        _probe_idempotency_key=_probe_idempotency_key,
        _post_json=_post_json,
        RESEND_ENDPOINT=RESEND_ENDPOINT,
        SEND_TIMEOUT_SECONDS=SEND_TIMEOUT_SECONDS,
        logger=logger)


def _send_now_at_call_time(to, subject, text, *, kind="mail"):
    """Resolve send_now through this module's globals at call time.

    The dispatch workers in mail_dispatch hold this trampoline, so
    patching mailer.send_now intercepts queued delivery too, not just
    the copy that was current when a worker thread started.
    """
    return send_now(to, subject, text, kind=kind)


def dispatch(to, subject, text, *, kind="mail"):
    """Queue one email for best-effort delivery. Never raises.

    Returns True when queued (or delivered inline under
    DATAWATCH_MAIL_SYNC=1), False when dropped. Callers must not treat
    True as proof of delivery.

    The queue, worker pool, and drop counting live in mail_dispatch
    (track OU). This wrapper passes this module's current globals at
    call time, so the established patch seams (mailer.send_now,
    mailer.transport_name, mailer._guard_blocked, mailer._count) keep
    governing dispatch exactly as before the split.
    """
    return _dispatch(
        to, subject, text, kind=kind,
        send_now=_send_now_at_call_time,
        transport_name=transport_name,
        guard_blocked=_guard_blocked,
        count=_count)
