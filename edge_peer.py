"""Trusted-peer, edge scheme, and client address helpers.

Extracted from edge.py (track KF). Patch target: patch names in
edge_peer, not edge; rebinding a name on edge does not affect
leaf-internal calls.
"""

import ipaddress
import os
from urllib.parse import urlsplit

from flask import request


_DEFAULT_PUBLIC_HOSTS = "datawatch.40.160.149.104.nip.io"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


_TRUSTED_PEER_NETWORKS = [
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                 "fc00::/7")
]


def _is_trusted_peer(ip):
    """Loopback or RFC1918/ULA peer: our own proxy or a developer.

    ipaddress.is_private is deliberately not used: it also covers
    documentation and reserved ranges (203.0.113.0/24 and friends),
    which must never be treated as a trusted proxy.
    """
    return ip.is_loopback or any(
        ip.version == net.version and ip in net
        for net in _TRUSTED_PEER_NETWORKS)


def _public_hostnames():
    """Hostnames that must be served over HTTPS.

    Sourced from the same environment the rest of the app uses for
    canonical URLs, so a domain change needs no code change.
    """
    hosts = set()
    for var in ("DATAWATCH_PUBLIC_ORIGIN", "DATAWATCH_BASE_URL"):
        value = os.environ.get(var, "").strip()
        if value:
            try:
                hostname = urlsplit(value).hostname
            except ValueError:
                hostname = None
            if hostname:
                hosts.add(hostname.lower().rstrip("."))
    configured = os.environ.get("DATAWATCH_ALLOWED_HOSTS", "")
    for entry in configured.split(","):
        entry = entry.strip().lower().rstrip(".")
        if entry and entry not in _LOOPBACK_HOSTS:
            hosts.add(entry)
    if not hosts:
        hosts = {_DEFAULT_PUBLIC_HOSTS}
    return hosts - _LOOPBACK_HOSTS


def _request_host_port():
    """(hostname, port-or-None) from the Host header."""
    host = (request.headers.get("Host") or request.host or "").strip().lower()
    if host.startswith("["):  # IPv6 literal, e.g. [::1]:5002
        end = host.find("]")
        if end == -1:
            return host, None
        rest = host[end + 1 :]
        port = rest[1:] if rest.startswith(":") else None
        return host[1:end], port
    hostname, separator, port = host.partition(":")
    return hostname.rstrip("."), port if separator else None


def edge_scheme():
    """Scheme the client used at the edge: "http" or "https".

    Direct TLS is unambiguous. Behind Caddy, see the module docstring
    for why X-Forwarded-Proto is read and how narrowly it is trusted.
    """
    if request.scheme == "https":
        return "https"
    peer = request.remote_addr or ""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return request.scheme
    if _is_trusted_peer(ip):
        proto = (
            request.headers.get("X-Forwarded-Proto", "")
            .split(",")[0]
            .strip()
            .lower()
        )
        if proto in ("http", "https"):
            return proto
    return request.scheme


def client_ip():
    """Best client address for rate limiting, never for auth.

    Behind Caddy (loopback/RFC1918 peer) the LAST X-Forwarded-For
    entry is used: it is the hop our own proxy appended (or the
    single value it set), while earlier entries are client-supplied
    and spoofable. From any other peer the header is ignored and
    the TCP peer is used. IPv6 addresses bucket by /64 so one
    allocation cannot rotate through unlimited throttle keys.
    Returns "" when no usable address exists; callers bucket that
    together.
    """
    peer = request.remote_addr or ""
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    chosen = peer_ip
    if _is_trusted_peer(peer_ip):
        forwarded = request.headers.get("X-Forwarded-For", "")
        for part in reversed(forwarded.split(",")):
            try:
                chosen = ipaddress.ip_address(part.strip())
                break
            except ValueError:
                continue
    if chosen.version == 6:
        if chosen.ipv4_mapped is not None:
            return str(chosen.ipv4_mapped)
        network = ipaddress.ip_network(f"{chosen}/64", strict=False)
        return str(network.network_address) + "/64"
    return str(chosen)
