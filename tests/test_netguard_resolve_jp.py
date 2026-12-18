"""Track JP pins: URL validation and DNS resolution leaf."""

import subprocess
import sys

import pytest

import netguard
import netguard_resolve

NAMES = [
    "MAX_URL_LENGTH", "NetGuardError", "_BLOCKED_IPV6",
    "_BLOCKED_SUFFIXES", "_DNS_SLOTS", "_LABEL", "_is_public",
    "_remaining", "resolve_public_ips", "validate_https_url",
]


def test_identity_across_leaf_and_netguard():
    for name in NAMES:
        assert getattr(netguard, name) is getattr(netguard_resolve, name)
    assert netguard.MAX_URL_LENGTH == 2048


def test_leaf_imports_without_netguard():
    code = (
        "import sys; import netguard_resolve; "
        "assert 'netguard' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_validate_and_resolve_round_trip():
    host, target = netguard.validate_https_url(
        "https://Example.com:443/x.csv?a=1"
    )
    assert (host, target) == ("example.com", "/x.csv?a=1")
    with pytest.raises(netguard.NetGuardError):
        netguard.validate_https_url("http://example.com/")
    with pytest.raises(netguard.NetGuardError):
        netguard.validate_https_url("https://127.0.0.1/")

    def resolver(hostname, port, type=None):
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    assert netguard.resolve_public_ips("example.com", resolver) == [
        "93.184.216.34"
    ]

    def private(hostname, port, type=None):
        return [(2, 1, 6, "", ("10.0.0.5", 443))]

    with pytest.raises(netguard.NetGuardError):
        netguard.resolve_public_ips("example.com", private)


def test_dns_slots_shared_and_remaining():
    assert netguard._DNS_SLOTS is netguard_resolve._DNS_SLOTS
    import time

    assert netguard._remaining(time.monotonic() + 5) > 0
    with pytest.raises(netguard.NetGuardError):
        netguard._remaining(time.monotonic() - 1)
