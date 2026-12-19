"""Pinned HTTPS transport for netguard.

Extracted from netguard.py (track LV). netguard re-exports every
name here; patch netguard_transport for leaf-internal behavior.
The connection goes to one pre-validated IP while TLS and the Host
header use the original hostname, so DNS is never consulted twice.
"""

import http.client
import io
import socket
import ssl
import time

from netguard_resolve import _remaining


class _DeadlineReader(io.RawIOBase):
    """Refresh the timeout before each socket read underlying HTTP buffering."""

    def __init__(self, sock, deadline):
        self._sock = sock
        self._raw = sock.makefile("rb", buffering=0)
        self._deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        self._sock.settimeout(_remaining(self._deadline))
        return self._raw.readinto(buffer)

    def close(self):
        self._raw.close()
        super().close()


class _DeadlineSocket:
    def __init__(self, sock, deadline):
        self._sock = sock
        self._deadline = deadline

    def makefile(self, mode):
        return io.BufferedReader(_DeadlineReader(self._sock, self._deadline))

    def sendall(self, data):
        self._sock.settimeout(_remaining(self._deadline))
        self._sock.sendall(data)

    def close(self):
        self._sock.close()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a fixed IP. self.host stays the hostname, so the Host header
    and certificate check use it while the socket goes to the pinned IP."""

    def __init__(self, ip, host, timeout):
        self.deadline = time.monotonic() + timeout
        context = ssl.create_default_context()
        super().__init__(host, 443, timeout=timeout, context=context)
        self._pinned_ip = ip
        self._tls_context = context

    def connect(self):
        family = socket.AF_INET6 if ":" in self._pinned_ip else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(_remaining(self.deadline))
            sock.connect((self._pinned_ip, 443))
            sock.settimeout(_remaining(self.deadline))
            tls = self._tls_context.wrap_socket(sock, server_hostname=self.host)
            self.sock = _DeadlineSocket(tls, self.deadline)
        except BaseException:
            sock.close()
            raise


def pinned_connection(ip, host, timeout):
    return _PinnedHTTPSConnection(ip, host, timeout)
