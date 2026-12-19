import io
import socket
import threading

import pytest

import netguard
import netguard_resolve
import netguard_transport
from netguard import NetGuardError

PUBLIC = "93.184.216.34"


def resolver_for(mapping, calls=None):
    def resolve(host, port, type=None):
        if calls is not None:
            calls.append(host)
        if host not in mapping:
            raise socket.gaierror("no such host")
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port),
            )
            for ip in mapping[host]
        ]

    return resolve


class FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read(self, n=-1):
        chunk, self.body = (self.body, b"") if n < 0 else (self.body[:n], self.body[n:])
        return chunk

    def close(self):
        self.closed = True


class FakeConnector:
    """Returns queued responses in order and records every connection."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, ip, host, timeout):
        connector = self

        class Conn:
            def request(self, method, target, body=None, headers=None):
                connector.calls.append(
                    {
                        "ip": ip,
                        "host": host,
                        "method": method,
                        "target": target,
                        "body": body,
                        "headers": headers,
                    }
                )

            def getresponse(self):
                return connector.responses.pop(0)

            def close(self):
                pass

        return Conn()


def csv_resp(body=b"a,b\n1,2\n", ctype="text/csv"):
    return FakeResp(200, {"Content-Type": ctype}, body)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/a.csv",
        "ftp://example.com/a.csv",
        "https://user:pw@example.com/a.csv",
        "https://user@example.com/a.csv",
        "https://example.com:8443/a.csv",
        "https://example.com:abc/a.csv",
        "https://localhost/a.csv",
        "https://foo.localhost/a.csv",
        "https://printer.local/a.csv",
        "https://127.0.0.1/a.csv",
        "https://[::1]/a.csv",
        "https://intranet/a.csv",
        "https://example.com/" + "a" * 3000,
        "https://exa mple.com/a.csv",
        "https://[::1",
        "https://[::1]example.com/a.csv",
        "https://example.com／private/a.csv",
        "https://example.com/%bad%",
        "https://example.com/\ud800",
        "",
    ],
)
def test_validate_rejects_unsafe_urls(url):
    with pytest.raises(NetGuardError):
        netguard.validate_https_url(url)


def test_validate_accepts_https_and_idna():
    assert netguard.validate_https_url("https://Example.com:443/x.csv?a=1") == (
        "example.com",
        "/x.csv?a=1",
    )
    host, target = netguard.validate_https_url("https://bücher.example/")
    assert host == "xn--bcher-kva.example" and target == "/"


@pytest.mark.parametrize(
    "ips",
    [
        ["10.0.0.5"],
        ["192.168.1.1"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["::1"],
        ["fe80::1%eth0"],
        ["fec0::1"],
        ["fd00::1"],
        ["ff01::1"],
        ["::"],
        ["2001:db8::1"],
        ["3fff::1"],
        ["2001:2::1"],
        ["2001:10::1"],
        ["2001:20::1"],
        ["2001::1"],
        ["2002::1"],
        ["64:ff9b::808:808"],
        ["64:ff9b:1::1"],
        ["100::1"],
        ["5f00::1"],
        ["::ffff:10.0.0.1"],
        [PUBLIC, "10.0.0.5"],
    ],
)
def test_resolve_rejects_any_non_public_answer(ips):
    with pytest.raises(NetGuardError):
        netguard.resolve_public_ips("example.com", resolver_for({"example.com": ips}))


def test_resolve_returns_public_ips_and_handles_failure():
    assert netguard.resolve_public_ips(
        "example.com", resolver_for({"example.com": [PUBLIC, PUBLIC]})
    ) == [PUBLIC]
    with pytest.raises(NetGuardError):
        netguard.resolve_public_ips("missing.example", resolver_for({}))


def test_fetch_success_connects_to_validated_ip_with_original_host():
    conn = FakeConnector(csv_resp(b"\xef\xbb\xbfa,b\n1,2\n"))
    text = netguard.fetch_https_csv(
        "https://example.com/data.csv?k=1",
        resolver=resolver_for({"example.com": [PUBLIC]}),
        connector=conn,
    )
    assert text == "a,b\n1,2\n"
    call = conn.calls[0]
    assert call["ip"] == PUBLIC and call["host"] == "example.com"
    assert call["method"] == "GET" and call["target"] == "/data.csv?k=1"
    assert "Cookie" not in call["headers"] and "Authorization" not in call["headers"]


def test_fetch_follows_relative_redirect_and_revalidates():
    calls = []
    conn = FakeConnector(
        FakeResp(302, {"Location": "https://cdn.example.org/x.csv"}),
        FakeResp(301, {"Location": "/y.csv"}),
        csv_resp(),
    )
    netguard.fetch_https_csv(
        "https://example.com/a.csv",
        resolver=resolver_for(
            {"example.com": [PUBLIC], "cdn.example.org": ["93.184.216.35"]}, calls
        ),
        connector=conn,
    )
    assert calls == ["example.com", "cdn.example.org", "cdn.example.org"]
    assert [c["target"] for c in conn.calls] == ["/a.csv", "/x.csv", "/y.csv"]
    assert conn.calls[2]["ip"] == "93.184.216.35"


@pytest.mark.parametrize(
    "location",
    [
        "https://internal.example/x.csv",
        "http://example.com/x.csv",
        "https://127.0.0.1/",
        "https://[::1",
        "https:///secret",
        "//[invalid]",
        "https://example.com／secret",
    ],
)
def test_fetch_refuses_redirect_to_unsafe_target(location):
    conn = FakeConnector(FakeResp(302, {"Location": location}))
    with pytest.raises(NetGuardError):
        netguard.fetch_https_csv(
            "https://example.com/a.csv",
            resolver=resolver_for(
                {"example.com": [PUBLIC], "internal.example": ["10.1.2.3"]}
            ),
            connector=conn,
        )
    assert len(conn.calls) == 1


def test_fetch_stops_redirect_loops():
    loop = [FakeResp(302, {"Location": "/a.csv"}) for _ in range(10)]
    conn = FakeConnector(*loop)
    with pytest.raises(NetGuardError, match="too many"):
        netguard.fetch_https_csv(
            "https://example.com/a.csv",
            resolver=resolver_for({"example.com": [PUBLIC]}),
            connector=conn,
        )
    assert len(conn.calls) == netguard.MAX_REDIRECTS + 1


@pytest.mark.parametrize(
    "resp",
    [
        csv_resp(b"x" * 101),
        FakeResp(200, {"Content-Type": "text/csv", "Content-Length": "999"}, b"a"),
        csv_resp(ctype="text/html; charset=utf-8"),
        csv_resp(ctype="application/json"),
        FakeResp(200, {"Content-Type": "text/csv", "Content-Encoding": "gzip"}, b"a"),
        FakeResp(404, {"Content-Type": "text/csv"}, b"a"),
        csv_resp(b"\xff\xfe bad"),
    ],
)
def test_fetch_rejects_bad_responses(resp):
    with pytest.raises(NetGuardError):
        netguard.fetch_https_csv(
            "https://example.com/a.csv",
            max_bytes=100,
            resolver=resolver_for({"example.com": [PUBLIC]}),
            connector=FakeConnector(resp),
        )


def test_error_messages_never_contain_url():
    secret_url = "https://hooks.example.com/T000/B000/supersecret"
    conn = FakeConnector(csv_resp(ctype="text/html"))
    with pytest.raises(NetGuardError) as exc:
        netguard.fetch_https_csv(
            secret_url,
            resolver=resolver_for({"hooks.example.com": [PUBLIC]}),
            connector=conn,
        )
    assert "supersecret" not in str(exc.value) and "hooks" not in str(exc.value)


def test_real_connection_pins_ip_and_does_not_resolve_again(monkeypatch):
    calls = []
    connected = []

    class RefusedSocket:
        def __init__(self, family, kind):
            assert (family, kind) == (socket.AF_INET, socket.SOCK_STREAM)

        def settimeout(self, seconds):
            assert 0 < seconds <= 10

        def connect(self, address):
            connected.append(address)
            raise ConnectionRefusedError("stop here")

        def close(self):
            pass

    monkeypatch.setattr(netguard.socket, "socket", RefusedSocket)
    with pytest.raises(NetGuardError, match="ConnectionRefusedError"):
        netguard.fetch_https_csv(
            "https://example.com/a.csv",
            resolver=resolver_for({"example.com": [PUBLIC]}, calls),
        )
    assert connected == [(PUBLIC, 443)]
    assert calls == ["example.com"]
    conn = netguard.pinned_connection(PUBLIC, "example.com", 5)
    assert conn.host == "example.com" and conn.port == 443


def test_post_json_returns_status_and_does_not_follow_redirects():
    conn = FakeConnector(
        FakeResp(200), FakeResp(302, {"Location": "https://x.example/"})
    )
    resolve = resolver_for({"hooks.example.com": [PUBLIC]})
    status = netguard.post_https_json(
        "https://hooks.example.com/abc",
        {"text": "hi"},
        resolver=resolve,
        connector=conn,
    )
    assert status == 200
    assert (
        conn.calls[0]["method"] == "POST" and conn.calls[0]["body"] == b'{"text": "hi"}'
    )
    assert conn.calls[0]["headers"]["Content-Type"] == "application/json"
    assert (
        netguard.post_https_json(
            "https://hooks.example.com/abc", {}, resolver=resolve, connector=conn
        )
        == 302
    )
    assert len(conn.calls) == 2


def test_post_json_refuses_private_target():
    with pytest.raises(NetGuardError):
        netguard.post_https_json(
            "https://hooks.example.com/abc",
            {},
            resolver=resolver_for({"hooks.example.com": ["169.254.169.254"]}),
            connector=FakeConnector(),
        )


def test_unicode_target_is_encoded_and_fragment_removed():
    host, target = netguard.validate_https_url("https://example.com/café?k=✓&k=%20#secret")
    assert host == "example.com"
    assert target == "/caf%C3%A9?k=%E2%9C%93&k=%20"


def test_dns_timeout_and_fail_fast_when_resolvers_are_busy(monkeypatch):
    monkeypatch.setattr(netguard_resolve, "_DNS_SLOTS", threading.BoundedSemaphore(1))
    entered = threading.Event()
    release = threading.Event()

    def stuck(*args, **kwargs):
        entered.set()
        release.wait(5)

    try:
        with pytest.raises(NetGuardError, match="timed out"):
            netguard.fetch_https_csv("https://example.com/", timeout=0.1, resolver=stuck)
        assert entered.is_set()
        with pytest.raises(NetGuardError, match="DNS resolution is busy"):
            netguard.fetch_https_csv("https://example.com/", resolver=stuck)
    finally:
        release.set()


@pytest.mark.parametrize("slow_headers", [False, True])
def test_socket_deadline_limits_trickled_response(monkeypatch, slow_headers):
    now = 0
    monkeypatch.setattr(netguard.time, "monotonic", lambda: now)
    headers = b"HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\n"
    if not slow_headers:
        headers += b"Connection: close\r\nContent-Length: 100\r\n\r\n"
    raw = io.BytesIO(headers + b"a" * 100)

    class TrickleSocket:
        def settimeout(self, seconds):
            self.timeout = seconds

        def connect(self, address):
            assert address == (PUBLIC, 443)

        def makefile(self, mode, *, buffering):
            return self

        def readinto(self, buffer):
            nonlocal now
            delay = 0.02
            if delay > self.timeout:
                now += self.timeout
                raise TimeoutError
            now += delay
            return raw.readinto(memoryview(buffer)[:1])

        def sendall(self, data):
            pass

        def close(self):
            pass

    class TestContext:
        def wrap_socket(self, sock, *, server_hostname):
            return sock

    monkeypatch.setattr(netguard.socket, "socket", lambda *_: TrickleSocket())
    monkeypatch.setattr(netguard_transport.ssl, "create_default_context", TestContext)
    budget = 1.8
    with pytest.raises(NetGuardError, match="timed out|TimeoutError"):
        netguard.fetch_https_csv(
            "https://example.com/", timeout=budget,
            resolver=resolver_for({"example.com": [PUBLIC]}),
        )
    assert now == pytest.approx(budget)


def test_redirects_share_remaining_budget(monkeypatch):
    now = 0
    monkeypatch.setattr(netguard.time, "monotonic", lambda: now)
    timeouts = []

    def connector(ip, host, timeout):
        nonlocal now
        timeouts.append(timeout)
        now += 2
        return FakeConnector(FakeResp(302, {"Location": "/same"}))(ip, host, timeout)

    with pytest.raises(NetGuardError, match="timed out"):
        netguard.fetch_https_csv(
            "https://example.com/", timeout=5,
            resolver=resolver_for({"example.com": [PUBLIC]}), connector=connector,
        )
    assert timeouts == [5, 3, 1]


def test_webhook_closes_without_reading_response_body():
    class UnreadableResponse(FakeResp):
        def read(self, n=-1):
            pytest.fail("Webhook delivery read the response body")

    resp = UnreadableResponse(204)
    assert netguard.post_https_json(
        "https://example.com/", {}, resolver=resolver_for({"example.com": [PUBLIC]}),
        connector=FakeConnector(resp),
    ) == 204
    assert resp.closed
