"""URL validation and public DNS resolution for netguard.

Extracted from netguard.py (track JP). netguard re-exports every
name here; patch netguard_resolve for leaf-internal behavior.
Error messages never include the URL, because source and webhook
URLs can carry secrets.
"""

import ipaddress
import queue
import re
import socket
import threading
import time
from urllib.parse import quote, urlsplit

MAX_URL_LENGTH = 2048
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain")
_DNS_SLOTS = threading.BoundedSemaphore(4)
_BLOCKED_IPV6 = tuple(
    ipaddress.ip_network(prefix)
    for prefix in (
        "::/96", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
        "2001:db8::/32", "3fff::/20", "2001:2::/48", "2001:10::/28",
        "2001:20::/28", "2001::/32", "2002::/16", "64:ff9b::/96",
        "64:ff9b:1::/48", "100::/64", "5f00::/16",
    )
)


class NetGuardError(Exception):
    """A refused or failed outbound request. str() is safe to show users."""


def validate_https_url(url):
    """Check a URL is a plain public https URL. Returns (ascii_host, target)."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise NetGuardError("URL is missing or too long.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise NetGuardError("URL must not contain spaces or control characters.")
    try:
        parts = urlsplit(url)
        target = quote(parts.path or "/", safe="/!$&'()*+,;=:@%")
        if parts.query:
            target += "?" + quote(parts.query, safe="/?!$&'()*+,;=:@%")
    except (ValueError, UnicodeError):
        raise NetGuardError("URL is malformed.") from None
    if any(ch in parts.netloc for ch in "[]\\"):
        raise NetGuardError("Use a valid DNS host name.")
    if parts.scheme.lower() != "https":
        raise NetGuardError("Only https:// URLs are allowed.")
    if parts.username is not None or parts.password is not None:
        raise NetGuardError("URLs with a username or password are not allowed.")
    try:
        port = parts.port
    except ValueError:
        raise NetGuardError("URL has an invalid port.") from None
    if parts.netloc.endswith(":") or port not in (None, 443):
        raise NetGuardError("Only the standard https port (443) is allowed.")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise NetGuardError("URL has no host name.")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise NetGuardError("URL host name is not valid.") from None
    try:
        ipaddress.ip_address(host)
        raise NetGuardError("Use a host name, not an IP address.")
    except ValueError:
        pass
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or not all(_LABEL.match(label) for label in labels)
        or labels[-1].isdigit()
    ):
        raise NetGuardError("URL host name is not a public DNS name.")
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        raise NetGuardError("URL host name is not a public DNS name.")
    if re.search(r"%(?![0-9a-fA-F]{2})", target):
        raise NetGuardError("URL has an invalid percent escape.")
    return host, target


def _is_public(ip):
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return _is_public(ip.ipv4_mapped)
        if any(ip in network for network in _BLOCKED_IPV6):
            return False
    return ip.is_global and not ip.is_multicast


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise NetGuardError("Outbound request timed out.")
    return seconds


def resolve_public_ips(hostname, resolver=socket.getaddrinfo, *, deadline=None):
    """Resolve once and return the addresses, only if every one is public."""
    if deadline is None:
        deadline = time.monotonic() + 10
    _remaining(deadline)
    if not _DNS_SLOTS.acquire(blocking=False):
        raise NetGuardError("DNS resolution is busy.")
    result = queue.Queue(maxsize=1)
    release_lock = threading.Lock()
    released = False

    def release_once():
        # Thread.start can raise after the OS thread is already running,
        # so the caller error path and the resolver thread can both try
        # to release. Only the first one may.
        nonlocal released
        with release_lock:
            if released:
                return
            released = True
        _DNS_SLOTS.release()

    def resolve():
        try:
            answers = resolver(hostname, 443, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError, ValueError, OverflowError):
            answers = None
        # Deliver before releasing: a release failure must never starve
        # the caller waiting on the result queue.
        result.put(answers)
        release_once()

    try:
        threading.Thread(target=resolve, daemon=True).start()
    except RuntimeError:
        release_once()
        raise NetGuardError("Could not start DNS resolution.") from None
    try:
        answers = result.get(timeout=_remaining(deadline))
    except queue.Empty:
        raise NetGuardError("Outbound request timed out.") from None
    if not answers:
        raise NetGuardError("Could not resolve the host name.")
    ips = {}
    for answer in answers:
        _remaining(deadline)
        raw = str(answer[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            raise NetGuardError("Host name resolved to an invalid address.") from None
        # One private answer poisons the whole set: a client might pick it.
        if not _is_public(ip):
            raise NetGuardError("Host name resolves to a private or reserved address.")
        ips[str(ip)] = None
    if not ips:
        raise NetGuardError("Could not resolve the host name.")
    return list(ips)
