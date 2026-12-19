"""Probe idempotency keys for the mailer (extracted in track LR).

A circuit-breaker probe send carries a provider idempotency key so
a crash after provider acceptance cannot duplicate the probe mail
within the provider dedupe window (track CR). The key is an
HMAC-SHA256 (track CY), so low-entropy mail content cannot be
dictionary-attacked from a provider log.

This module is the patch target for the probe key: tests and callers
patch mail_probe_key._probe_idempotency_key, not the re-export on
mailer. mailer re-exports both names so existing callers that read
them through mailer keep working unchanged.
"""

import hashlib
import hmac
import os
import secrets

# Salt for probe idempotency keys (track CY): the app
# secret when configured, so the key is stable across
# restarts and a crash retry reuses it; otherwise a
# per-process random salt, matching the ephemeral
# secret the app itself falls back to. Either way the
# key is an HMAC, so low-entropy mail content cannot
# be dictionary-attacked from a provider log.
_EPHEMERAL_IDEMPOTENCY_SALT = secrets.token_bytes(32)


def _probe_idempotency_key(incident, kind, to, subject,
                           text):
    """Provider idempotency key for one probe send.

    HMAC-SHA256 keyed with the app secret (domain
    separated), over the pause incident plus the mail
    content: same incident and same mail reuse the key
    so the provider dedupes a crash retry, a later
    incident gets a fresh key and really sends. No
    address or body leaves in the key, and without the
    secret the content cannot be guessed back from it.
    """
    secret = os.environ.get("DATAWATCH_SECRET", "")
    root = (secret.encode("utf-8") if secret
            else _EPHEMERAL_IDEMPOTENCY_SALT)
    # Dedicated subkey, so this purpose never shares
    # key material with sessions or tokens even though
    # it derives from the same configured secret.
    key = hmac.new(
        root, b"datawatch/mail-probe-idempotency/key/v1",
        hashlib.sha256).digest()
    # Length-prefixed fields: no boundary-shift
    # collision between recipient, subject, and body.
    fields = ("datawatch/mail-probe-idempotency/v1",
              incident, kind, to.strip().lower(),
              subject, text)
    message = b"".join(
        str(len(part.encode("utf-8"))).encode("ascii")
        + b":" + part.encode("utf-8")
        for part in fields)
    digest = hmac.new(key, message,
                      hashlib.sha256).hexdigest()
    return "datawatch-probe-" + digest[:48]
