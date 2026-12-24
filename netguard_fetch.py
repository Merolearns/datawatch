"""File fetch over pinned HTTPS, split out of netguard.

The fetch group (URL opening, redirect handling, the optional source
auth header check, and the bounded file download) lives here; netguard
re-exports every name so existing callers and patch points keep working
unchanged. This leaf imports only the resolve and transport leaves,
never netguard itself. Patch fetch behavior here; patching a name on
netguard does not affect calls made inside this module.
"""

import http.client
import socket
import time
from urllib.parse import urljoin, urlsplit

from netguard_resolve import (  # noqa: F401  (re-exported)
    NetGuardError,
    _remaining,
    resolve_public_ips,
    validate_https_url,
)
from netguard_transport import _PinnedHTTPSConnection, pinned_connection

MAX_REDIRECTS = 3
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
CSV_CONTENT_TYPES = {
    "text/csv",
    "text/plain",
    "application/csv",
    "application/octet-stream",
    "application/vnd.ms-excel",
}
XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)
JSON_CONTENT_TYPES = {
    "application/json",
    "application/x-ndjson",
    "application/ndjson",
}
FILE_CONTENT_TYPES = CSV_CONTENT_TYPES | {XLSX_CONTENT_TYPE} | JSON_CONTENT_TYPES
USER_AGENT = "DataWatch-Fetcher/1.0"


def _open(url, resolver, connector, deadline):
    host, target = validate_https_url(url)
    ip = resolve_public_ips(host, resolver, deadline=deadline)[0]
    conn = connector(ip, host, _remaining(deadline))
    if isinstance(conn, _PinnedHTTPSConnection):
        conn.deadline = deadline
    return conn, target


def _redirect_url(url, location):
    try:
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in location):
            raise ValueError
        parts = urlsplit(location)
        if (parts.scheme or location.startswith("//")) and not parts.netloc:
            raise ValueError
        return urljoin(url, location)
    except (ValueError, UnicodeError):
        raise NetGuardError("Source redirect is malformed.") from None


EXTRA_HEADER_NAMES = ("Authorization", "X-API-Key")
EXTRA_HEADER_VALUE_MAX = 4096


def _validated_extra_header(extra_header):
    """Canonical (name, value) for the optional source auth header.

    Only allowlisted header names, no control characters in the value
    (header injection), bounded length. Raises NetGuardError.
    """
    if extra_header is None:
        return None
    name, value = extra_header
    canonical = next(
        (allowed for allowed in EXTRA_HEADER_NAMES
         if allowed.lower() == (name or "").strip().lower()),
        None,
    )
    if canonical is None:
        raise NetGuardError("Source header name is not allowed.")
    value = value or ""
    if not value or len(value) > EXTRA_HEADER_VALUE_MAX:
        raise NetGuardError("Source header value is empty or too long.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise NetGuardError("Source header value contains control characters.")
    return canonical, value


def fetch_https_file(
    url,
    max_bytes=DEFAULT_MAX_BYTES,
    timeout=10,
    resolver=socket.getaddrinfo,
    connector=pinned_connection,
    extra_header=None,
):
    """GET a CSV, XLSX, JSON, or NDJSON file over pinned HTTPS.

    Returns (body bytes, content type) or raises NetGuardError. Deciding
    which format the body really is (content over declared type) is
    the caller's job; this layer only refuses content types that are
    none of those formats.

    extra_header is an optional (name, value) auth header sent only to
    the original host; a redirect to a different host strips it, so a
    source credential never leaks to a third party.
    """
    extra_header = _validated_extra_header(extra_header)
    original_host = validate_https_url(url)[0]
    deadline = time.monotonic() + timeout
    for _hop in range(MAX_REDIRECTS + 1):
        conn, target = _open(url, resolver, connector, deadline)
        resp = None
        try:
            _remaining(deadline)
            headers = {
                "Accept": (
                    "text/csv, "
                    "application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet, application/json, "
                    "application/x-ndjson, text/plain;q=0.9, */*;q=0.1"
                ),
                "Accept-Encoding": "identity",
                "User-Agent": USER_AGENT,
                "Connection": "close",
            }
            if extra_header and validate_https_url(url)[0] == original_host:
                headers[extra_header[0]] = extra_header[1]
            conn.request("GET", target, headers=headers)
            _remaining(deadline)
            resp = conn.getresponse()
            _remaining(deadline)
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader("Location")
                if not location:
                    raise NetGuardError("Source redirected without a location.")
                url = _redirect_url(url, location)
                continue
            if resp.status != 200:
                raise NetGuardError(f"Source returned HTTP {resp.status}.")
            ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype and ctype not in FILE_CONTENT_TYPES:
                raise NetGuardError(
                    "Source did not return CSV, XLSX, JSON, or NDJSON "
                    "(content type refused)."
                )
            encoding = (
                (resp.getheader("Content-Encoding") or "identity").strip().lower()
            )
            if encoding != "identity":
                raise NetGuardError(
                    "Source returned compressed content, which is refused."
                )
            length = resp.getheader("Content-Length")
            if length:
                try:
                    if int(length) > max_bytes:
                        raise NetGuardError("Source file is larger than the size limit.")
                except ValueError:
                    raise NetGuardError("Source returned an invalid content length.") from None
            body = bytearray()
            read_chunk = getattr(resp, "read1", resp.read)
            while len(body) <= max_bytes:
                _remaining(deadline)
                chunk = read_chunk(min(65536, max_bytes + 1 - len(body)))
                _remaining(deadline)
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > max_bytes:
                raise NetGuardError("Source file is larger than the size limit.")
            return bytes(body), ctype
        except (OSError, http.client.HTTPException) as exc:
            raise NetGuardError(
                f"Could not fetch the source ({type(exc).__name__})."
            ) from None
        finally:
            if resp is not None:
                resp.close()
            conn.close()
    raise NetGuardError("Source redirected too many times.")
