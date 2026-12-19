"""Track LV pins: pinned HTTPS transport leaf."""

import pickle
import subprocess
import sys
import time

import netguard
import netguard_transport

NAMES = [
    "_DeadlineReader", "_DeadlineSocket",
    "_PinnedHTTPSConnection", "pinned_connection",
]


def test_identity_across_leaf_and_netguard():
    for name in NAMES:
        assert getattr(netguard, name) is getattr(netguard_transport, name)


def test_leaf_imports_without_netguard():
    code = (
        "import sys; import netguard_transport; "
        "assert 'netguard' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pinned_connection_round_trip():
    conn = netguard.pinned_connection("93.184.216.34", "example.com", 5)
    assert isinstance(conn, netguard_transport._PinnedHTTPSConnection)
    assert conn.host == "example.com"
    assert conn._pinned_ip == "93.184.216.34"
    assert conn.deadline <= time.monotonic() + 5


class _FakeRaw:
    def __init__(self):
        self.closed = False

    def readinto(self, buffer):
        buffer[:3] = b"abc"
        return 3

    def close(self):
        self.closed = True


class _FakeSock:
    def __init__(self):
        self.timeouts = []
        self.sent = []
        self.closed = False
        self.raw = _FakeRaw()

    def makefile(self, mode, buffering=0):
        return self.raw

    def settimeout(self, value):
        self.timeouts.append(value)

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True


def test_deadline_wrappers_round_trip():
    deadline = time.monotonic() + 30
    sock = _FakeSock()
    reader = netguard_transport._DeadlineReader(sock, deadline)
    assert reader.readable()
    buffer = bytearray(8)
    assert reader.readinto(buffer) == 3
    assert bytes(buffer[:3]) == b"abc"
    assert sock.timeouts and sock.timeouts[-1] > 0
    reader.close()
    assert sock.raw.closed

    wrapped = netguard_transport._DeadlineSocket(sock, deadline)
    wrapped.sendall(b"ping")
    assert sock.sent == [b"ping"]
    wrapped.close()
    assert sock.closed


def test_pickle_by_leaf_path():
    fn = pickle.loads(pickle.dumps(netguard_transport.pinned_connection))
    assert fn is netguard_transport.pinned_connection
    old = pickle.loads(pickle.dumps(netguard.pinned_connection))
    assert old is netguard_transport.pinned_connection
