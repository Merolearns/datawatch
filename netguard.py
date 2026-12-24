"""Outbound HTTPS with SSRF defenses, standard library only.

Every request validates the URL, resolves the host once, requires every
answer to be a public address, then connects to that exact address. TLS is
verified against the original hostname and the Host header carries it, so a
second DNS lookup (the DNS rebinding trick) never happens. Error messages
never include the URL, because source and webhook URLs can carry secrets.
"""

import http.client
import json
import socket
import time

from netguard_resolve import (  # noqa: F401  (re-exported)
    MAX_URL_LENGTH,
    NetGuardError,
    _BLOCKED_IPV6,
    _BLOCKED_SUFFIXES,
    _DNS_SLOTS,
    _LABEL,
    _is_public,
    _remaining,
    resolve_public_ips,
    validate_https_url,
)

from netguard_transport import (  # noqa: F401  (re-exported)
    _DeadlineReader,
    _DeadlineSocket,
    _PinnedHTTPSConnection,
    pinned_connection,
)

from netguard_fetch import (  # noqa: F401  (re-exported)
    CSV_CONTENT_TYPES,
    DEFAULT_MAX_BYTES,
    EXTRA_HEADER_NAMES,
    EXTRA_HEADER_VALUE_MAX,
    FILE_CONTENT_TYPES,
    JSON_CONTENT_TYPES,
    MAX_REDIRECTS,
    USER_AGENT,
    XLSX_CONTENT_TYPE,
    _open,
    _redirect_url,
    _validated_extra_header,
    fetch_https_file,
)


def fetch_https_csv(
    url,
    max_bytes=DEFAULT_MAX_BYTES,
    timeout=10,
    resolver=socket.getaddrinfo,
    connector=pinned_connection,
):
    """GET a CSV over pinned HTTPS. Returns decoded text or raises NetGuardError."""
    body, ctype = fetch_https_file(
        url,
        max_bytes=max_bytes,
        timeout=timeout,
        resolver=resolver,
        connector=connector,
    )
    if ctype == XLSX_CONTENT_TYPE:
        raise NetGuardError("Source returned XLSX, not CSV.")
    if ctype in JSON_CONTENT_TYPES:
        raise NetGuardError("Source returned JSON, not CSV.")
    try:
        return body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NetGuardError("Source file is not UTF-8 text.") from None


def post_https_json(
    url, payload, timeout=5, resolver=socket.getaddrinfo,
    connector=pinned_connection, extra_headers=None,
    body_bytes=None
):
    """POST JSON over pinned HTTPS without following redirects. Returns status.

    extra_headers (track CR) carries caller markers such
    as the recovery-test probe header; names and values
    are fixed strings chosen by the caller, never user
    input, and cannot override the transport headers.
    """
    deadline = time.monotonic() + timeout
    # body_bytes lets the caller sign the exact bytes sent
    # (track DA); otherwise the payload is serialized here.
    body = (body_bytes if body_bytes is not None
            else json.dumps(payload).encode("utf-8"))
    conn, target = _open(url, resolver, connector, deadline)
    resp = None
    try:
        _remaining(deadline)
        conn.request(
            "POST",
            target,
            body=body,
            headers={
                **(extra_headers or {}),
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                "Connection": "close",
            },
        )
        _remaining(deadline)
        resp = conn.getresponse()
        _remaining(deadline)
        return resp.status
    except (OSError, http.client.HTTPException) as exc:
        raise NetGuardError(
            f"Could not deliver the webhook ({type(exc).__name__})."
        ) from None
    finally:
        if resp is not None:
            resp.close()
        conn.close()
