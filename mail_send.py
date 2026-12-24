"""The actual mail send: HTTP poster and one-delivery attempt (track PL).

Split out of mailer.py. This leaf owns the Resend HTTP POST and the
send_now body: transport check, unconfigured check, guard reservation,
header hygiene, probe idempotency key, outcome recording, and failure
counting. Everything else about mail (config, caps, circuit breaker,
probe keys, dispatch queue) stays in its existing leaf; mailer.py is
now the facade that re-exports them all.

This slice could not be a pure re-export move, because the established
patch seams run through mailer's globals: tests patch
mailer._post_json (the fake HTTP layer) and the guard collaborators
mailer hands out, and callers patch mailer.send_now itself. So
mailer.send_now stays as a thin wrapper with the exact original
signature that passes mailer's current globals at call time through
this module's object, and mailer._post_json stays as a thin wrapper
that delegates here. Consequences, all pinned in
tests/test_mail_send_pl.py:

- Patching mailer._post_json governs what a send posts, because the
  wrapper reads it from mailer's globals on every call.
- Patching mailer.send_now replaces the public entry, exactly as
  before; mailer.dispatch's trampoline resolves it the same way.
- Patching mail_send.send_now or mail_send.post_json intercepts the
  wrapper's delegation, because the wrappers call through this
  module's object.
- The collaborators are required keyword arguments with no defaults:
  calling this leaf's send_now directly without them raises TypeError
  and sends nothing. The leaf never imports mailer.

The logger is injected too: it is mailer's logger, name "mailer",
because log routing and filters key on that name.

Behavior is unchanged in every detail, including the known mail
circuit probe mirror-expiry quirk, which lives in the probe and caps
leaves and is preserved verbatim, not fixed here. The API key is read
from the environment at send time and held only for the call; it is
never stored or logged.
"""

import json
import os
import urllib.error
import urllib.request


def post_json(url, payload, headers, timeout):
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


def send_now(to, subject, text, *, kind="mail",
             transport_name, _recipient_domain, _count, _reserve_send,
             _record_outcome, _probe_idempotency_key, _post_json,
             RESEND_ENDPOINT, SEND_TIMEOUT_SECONDS, logger):
    """Attempt one delivery. Returns True only if a real transport
    accepted it. Never raises; never logs the address, subject, body,
    token, or API key.

    The keyword arguments after kind are the collaborators the
    mailer.send_now wrapper injects from mailer's current globals at
    call time; they are required, with no defaults, so this leaf fails
    closed when called without them.
    """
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
