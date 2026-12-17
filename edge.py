"""Edge behavior: HTTPS redirect, security headers, error pages, favicon.

Deployment shape: Caddy terminates TLS on the public host and reverse
proxies to this app over plain HTTP on the container network. Flask
therefore sees scheme "http" for both real HTTPS and real HTTP public
requests. The only signal that distinguishes them is the
X-Forwarded-Proto header Caddy sets (Caddy overwrites any
client-supplied value with the scheme the client actually used).

That header is read here for exactly two decisions: whether to
redirect a plain-HTTP public request to HTTPS, and whether to emit
HSTS. It is only honored when the immediate TCP peer is loopback or a
private address, which in production is our own Caddy container and
locally is a developer process. External clients cannot reach this app
except through Caddy, so they cannot spoof it. It is never used for
auth, host allowlisting, or URL building; public URLs keep
using the allowlist in checker.public_base(). X-Forwarded-For is read
for exactly one decision, the per-IP login throttle key, under the
same peer condition: Caddy is the only ingress and replaces the
header with the address it accepted the connection from.

Loopback and localhost hosts never redirect, and /healthz never
redirects, so the container healthcheck (localhost:5001) and the
deploy smoke test (127.0.0.1:5002) keep working over plain HTTP.

Hidden-cost guard (track CF): a blunt per-address request cap runs
here because the shared Caddy has no rate-limit plugin and no CDN or
WAF sits in front yet. It is deliberately generous; the expensive
paths (checker, login, ingest, fetch, webhook, mail) carry their own
much lower hard caps. DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE overrides
the default and 0 disables it for a local load test. Static assets,
the favicon, and /healthz are exempt so page loads and healthchecks
never trip it.
"""

import collections
import hashlib
import ipaddress
import os
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import g, redirect, render_template, request, session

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


def csp_nonce():
    """Per-request CSP nonce, created lazily so error pages get one too."""
    nonce = g.get("csp_nonce")
    if not nonce:
        nonce = secrets.token_urlsafe(16)
        g.csp_nonce = nonce
    return nonce


def render_error(status, title, message, link=None,
                 focus_heading=False):
    return (
        render_template(
            "error.html", status=status, title=title,
            message=message, link=link,
            focus_heading=focus_heading),
        status,
    )


def _edge_rate_limit(app):
    raw = app.config.get("EDGE_RATE_LIMIT_PER_MINUTE")
    if raw is None:
        raw = os.environ.get(
            "DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE", "1800")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 1800


def register_edge(app):
    rate_lock = threading.Lock()

    @app.before_request
    def _rate_limit():
        if not hasattr(g, "unread_alerts"):
            g.unread_alerts = 0
        if not hasattr(g, "guard_notice"):
            g.guard_notice = False
        limit = _edge_rate_limit(app)
        if not limit:
            return None
        if request.endpoint in ("static", "favicon", "healthz"):
            return None
        if request.path == "/healthz":
            return None
        # Hash the bucketed address: the limiter never needs to hold
        # a raw client address in memory.
        key = hashlib.sha256(
            client_ip().encode("utf-8")).hexdigest()[:16]
        now = time.monotonic()
        state = app.extensions.setdefault("edge_rate", {})
        with rate_lock:
            if len(state) > 10000:
                for stale in [
                        k for k, hits in state.items()
                        if not hits or hits[-1] <= now - 60]:
                    del state[stale]
            hits = state.setdefault(key, collections.deque())
            while hits and hits[0] <= now - 60:
                hits.popleft()
            if len(hits) >= limit:
                retry = max(1, int(hits[0] + 60 - now) + 1)
                body, status = render_error(
                    429,
                    "Too many requests",
                    "This address has made too many requests "
                    "in the last minute. Wait a moment and "
                    "try again.",
                    focus_heading=True,
                )
                response = app.make_response((body, status))
                response.headers["Retry-After"] = str(retry)
                return response
            hits.append(now)
        return None

    @app.before_request
    def _https_redirect():
        # Defaults the base template expects, set early so error pages
        # render even when a later hook (CSRF body parsing) rejects the
        # request before the normal hooks run. The alerts hook overwrites
        # unread_alerts with the real count.
        if not hasattr(g, "unread_alerts"):
            g.unread_alerts = 0
        if not hasattr(g, "guard_notice"):
            g.guard_notice = False
        csp_nonce()
        if request.path == "/healthz":
            return None
        hostname, port = _request_host_port()
        if hostname in _LOOPBACK_HOSTS or hostname not in _public_hostnames():
            return None
        if edge_scheme() == "https":
            return None
        # Keep an explicit nonstandard port (a custom host may serve
        # HTTPS there); the standard HTTP port maps to standard HTTPS.
        authority = hostname
        if port and port.isdigit() and int(port) not in (80, 443):
            authority = f"{hostname}:{port}"
        target = f"https://{authority}{request.path}"
        if request.query_string:
            target += "?" + request.query_string.decode("utf-8", "replace")
        # 301 for reads; 308 keeps the method for writes so an API or
        # form POST is not silently turned into a GET.
        code = 301 if request.method in ("GET", "HEAD") else 308
        return redirect(target, code=code)

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "; ".join(
                [
                    "default-src 'self'",
                    f"script-src 'self' 'nonce-{csp_nonce()}'",
                    "style-src 'self'",
                    "img-src 'self' data:",
                    "font-src 'self'",
                    "connect-src 'self'",
                    "form-action 'self'",
                    "base-uri 'self'",
                    "frame-ancestors 'none'",
                    "object-src 'none'",
                ]
            ),
        )
        if (
            edge_scheme() == "https"
            and _request_host_port()[0] in _public_hostnames()
        ):
            # HSTS only over HTTPS and only for a known public host, so a
            # stray Host header cannot pin a name we do not own. No
            # preload and no includeSubDomains: the domain may still
            # change, there are no subdomains to protect, and both are
            # hard to undo once browsers cache them.
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000",
            )
        return response

    @app.context_processor
    def _edge_context():
        return {"csp_nonce": csp_nonce}

    @app.route("/favicon.ico")
    def favicon():
        response = app.send_static_file("favicon.svg")
        # The .ico URL is unversioned, so it gets a day, not the
        # one-year cache versioned static URLs get.
        response.cache_control.max_age = 86400
        return response

    @app.errorhandler(400)
    def _bad_request(error):
        # A stale form (track BC): the CSRF token no longer
        # matches the session, usually because the session
        # expired or the form sat open past the token lifetime.
        # The bare framework page gave a keyboard user no skip
        # link, no focus landing, and no recovery path, and
        # said nothing about the builder draft kept in the
        # browser. Name the problem and the way back.
        description = getattr(error, "description", "") or ""
        if "CSRF" in description:
            return render_error(
                400,
                "That form has expired",
                "This submit did not go through, so nothing "
                "changed on your account. The form no longer "
                "matches your signed-in session. Reload the "
                "form page and submit again. If you were "
                "editing a contract, what you typed is kept "
                "as a builder draft in this browser and will "
                "be offered back when you return to the "
                "builder.",
                link=("/", "Return to your datasets"),
                focus_heading=True,
            )
        return render_error(
            400,
            "That request was not valid",
            "The server could not accept that request. Go "
            "back, check what you entered, and try again, or "
            "start from the home page.",
            focus_heading=True,
        )

    @app.errorhandler(404)
    def _not_found(error):
        # Track EB: a signed-in probe of an object route that is
        # not theirs (or does not exist) is audited by endpoint
        # name only, never path, id, or payload, so the record
        # cannot confirm what exists. Plain unknown URLs and
        # anonymous hits are not audited.
        try:
            actor = session.get("user_id")
            rule = request.url_rule
            if actor and rule is not None and request.view_args:
                if {"dataset_id", "run_id", "message_id",
                        "link_id", "alert_id"} & set(request.view_args):
                    import store as _store
                    _store.audit_security_event(
                        app.config["DB_PATH"], actor,
                        "refused_object_access", rule.endpoint)
        except Exception:  # noqa: BLE001 - deliberate: audit logging must never change the 404
            pass
        return render_error(
            404,
            "Page not found",
            "That page does not exist, or the link has expired. "
            "Check the address, or start from the home page.",
        )

    @app.errorhandler(413)
    def _too_large(error):
        return render_error(
            413,
            "That file is too large",
            "Uploads are limited to 5 MB. Split the file or remove "
            "columns you do not need checked, then try again.",
        )

    @app.errorhandler(500)
    def _server_error(error):
        app.logger.exception("event=unhandled_error")
        return render_error(
            500,
            "Something went wrong",
            "The server hit an unexpected error. Your saved contracts "
            "and runs are not affected. Try again in a moment.",
        )
