"""Track KF pins: edge peer helpers extracted to edge_peer."""

import ipaddress
import subprocess
import sys

import edge
import edge_peer
from flask import Flask

NAMES = (
    "_DEFAULT_PUBLIC_HOSTS",
    "_LOOPBACK_HOSTS",
    "_TRUSTED_PEER_NETWORKS",
    "_is_trusted_peer",
    "_public_hostnames",
    "_request_host_port",
    "client_ip",
    "edge_scheme",
)


def test_identity_across_modules():
    for name in NAMES:
        assert getattr(edge, name) is getattr(edge_peer, name)


def test_leaf_imports_without_edge():
    code = (
        "import sys, edge_peer; "
        "assert 'edge' not in sys.modules, sorted(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_trusted_peer_and_hostnames_round_trip(monkeypatch):
    assert edge_peer._is_trusted_peer(ipaddress.ip_address("127.0.0.1"))
    assert edge_peer._is_trusted_peer(ipaddress.ip_address("172.16.0.5"))
    assert not edge_peer._is_trusted_peer(
        ipaddress.ip_address("203.0.113.9"))
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("DATAWATCH_BASE_URL", raising=False)
    monkeypatch.delenv("DATAWATCH_ALLOWED_HOSTS", raising=False)
    assert edge_peer._public_hostnames() == {
        "datawatch.40.160.149.104.nip.io"}


def test_scheme_and_client_ip_round_trip():
    app = Flask(__name__)
    headers = {
        "Host": "example.com:8443",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-For": "198.51.100.7, 203.0.113.9",
    }
    with app.test_request_context(
            "/", headers=headers,
            environ_base={"REMOTE_ADDR": "172.16.0.2"}):
        assert edge_peer._request_host_port() == ("example.com", "8443")
        assert edge_peer.edge_scheme() == "https"
        assert edge_peer.client_ip() == "203.0.113.9"
    with app.test_request_context(
            "/", headers=headers,
            environ_base={"REMOTE_ADDR": "203.0.113.9"}):
        assert edge_peer.edge_scheme() == "http"
        assert edge_peer.client_ip() == "203.0.113.9"
