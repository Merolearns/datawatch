"""Track PS pins: the file-fetch group lives in netguard_fetch.

netguard re-exports every moved name identically; the leaf never
imports netguard; fetch behavior (bounded download, redirect handling,
extra header only to the original host) is unchanged.
"""

import pickle
import socket
import subprocess
import sys

import pytest

import netguard
import netguard_fetch

PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def _resolver(host, *args, **kwargs):
    return PUBLIC


class _Resp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self._headers = headers or {}
        self._body = body

    def getheader(self, name):
        return self._headers.get(name)

    def read(self, n=-1):
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk

    def close(self):
        pass


class _Conn:
    def __init__(self, resp, requests):
        self._resp = resp
        self._requests = requests

    def request(self, method, target, headers=None):
        self._requests.append((method, target, dict(headers or {})))

    def getresponse(self):
        return self._resp

    def close(self):
        pass


def _connector_factory(responses, log):
    queue = list(responses)

    def connector(ip, host, timeout):
        log["hosts"].append(host)
        return _Conn(queue.pop(0), log["requests"])

    return connector


def test_moved_functions_reexported_identically():
    for name in ("fetch_https_file", "_open", "_redirect_url",
                 "_validated_extra_header"):
        assert getattr(netguard, name) is getattr(netguard_fetch, name)
        assert getattr(netguard_fetch, name).__module__ == "netguard_fetch"


def test_moved_constants_reexported_identically():
    for name in ("MAX_REDIRECTS", "DEFAULT_MAX_BYTES", "CSV_CONTENT_TYPES",
                 "XLSX_CONTENT_TYPE", "JSON_CONTENT_TYPES",
                 "FILE_CONTENT_TYPES", "USER_AGENT", "EXTRA_HEADER_NAMES",
                 "EXTRA_HEADER_VALUE_MAX"):
        assert getattr(netguard, name) is getattr(netguard_fetch, name)


def test_leaf_imports_without_netguard():
    code = (
        "import sys; import netguard_fetch; "
        "assert 'netguard' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path():
    blob = pickle.dumps(netguard_fetch.fetch_https_file)
    assert pickle.loads(blob) is netguard_fetch.fetch_https_file
    old_path = b"cnetguard\nfetch_https_file\n."
    assert pickle.loads(old_path) is netguard.fetch_https_file


def test_fetch_round_trip():
    log = {"hosts": [], "requests": []}
    connector = _connector_factory(
        [_Resp(200, {"Content-Type": "text/csv"}, b"a,b\n1,2\n")], log)
    body, ctype = netguard_fetch.fetch_https_file(
        "https://example.com/feed.csv", resolver=_resolver,
        connector=connector)
    assert body == b"a,b\n1,2\n"
    assert ctype == "text/csv"
    assert log["hosts"] == ["example.com"]


def test_fetch_redirect_revalidates_and_follows():
    log = {"hosts": [], "requests": []}
    connector = _connector_factory(
        [_Resp(302, {"Location": "/next.csv"}),
         _Resp(200, {"Content-Type": "text/csv"}, b"x\n")], log)
    body, _ctype = netguard_fetch.fetch_https_file(
        "https://example.com/feed.csv", resolver=_resolver,
        connector=connector)
    assert body == b"x\n"
    assert log["hosts"] == ["example.com", "example.com"]
    assert log["requests"][1][1] == "/next.csv"


def test_fetch_refuses_private_resolution():
    def resolver(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("10.0.0.5", 443))]

    with pytest.raises(netguard.NetGuardError):
        netguard_fetch.fetch_https_file(
            "https://example.com/feed.csv", resolver=resolver,
            connector=lambda *a: None)


def test_extra_header_only_sent_to_original_host():
    requests = []
    responses = [
        _Resp(302, {"Location": "https://other.example.net/x.csv"}),
        _Resp(200, {"Content-Type": "text/csv"}, b"x\n"),
    ]

    def connector(ip, host, timeout):
        return _Conn(responses.pop(0), requests)

    netguard_fetch.fetch_https_file(
        "https://example.com/feed.csv", resolver=_resolver,
        connector=connector, extra_header=("Authorization", "Bearer s3cr3t"))
    assert requests[0][2].get("Authorization") == "Bearer s3cr3t"
    assert "Authorization" not in requests[1][2]


def test_validated_extra_header_round_trips():
    assert netguard_fetch._validated_extra_header(None) is None
    assert netguard_fetch._validated_extra_header(
        ("authorization", "Bearer x")) == ("Authorization", "Bearer x")
    assert netguard_fetch._validated_extra_header(
        ("x-api-key", "k")) == ("X-API-Key", "k")
    with pytest.raises(netguard.NetGuardError):
        netguard_fetch._validated_extra_header(("Cookie", "a=b"))
    with pytest.raises(netguard.NetGuardError):
        netguard_fetch._validated_extra_header(
            ("Authorization", "bad\nvalue"))
    with pytest.raises(netguard.NetGuardError):
        netguard_fetch._validated_extra_header(("Authorization", ""))


def test_redirect_url_rejects_malformed():
    assert netguard_fetch._redirect_url(
        "https://example.com/a", "/b") == "https://example.com/b"
    with pytest.raises(netguard.NetGuardError):
        netguard_fetch._redirect_url("https://example.com/a", "ht tp://x")
    with pytest.raises(netguard.NetGuardError):
        netguard_fetch._redirect_url("https://example.com/a", "//")


def test_fetch_https_csv_uses_netguard_global_fetch():
    original = netguard.fetch_https_file
    try:
        netguard.fetch_https_file = (
            lambda url, **kw: (b"a\n", netguard.XLSX_CONTENT_TYPE))
        with pytest.raises(netguard.NetGuardError):
            netguard.fetch_https_csv("https://example.com/f.csv")
        netguard.fetch_https_file = lambda url, **kw: (b"a,b\n", "text/csv")
        assert netguard.fetch_https_csv("https://example.com/f.csv") == "a,b\n"
    finally:
        netguard.fetch_https_file = original


def test_fetch_size_limit_enforced():
    log = {"hosts": [], "requests": []}
    connector = _connector_factory(
        [_Resp(200, {"Content-Type": "text/csv"}, b"0123456789")], log)
    with pytest.raises(netguard.NetGuardError):
        netguard_fetch.fetch_https_file(
            "https://example.com/feed.csv", max_bytes=4,
            resolver=_resolver, connector=connector)
