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
never trip it. The limiter itself lives in edge_rate_limit.py;
register_edge wires its hook in first, before the HTTPS redirect.
The error renderer and the framework error handlers live in
edge_errors.py; register_edge wires them in last.
"""

import secrets

from flask import g, redirect, request

from edge_errors import register_error_handlers, render_error  # noqa: F401

from edge_peer import (  # noqa: F401
    _DEFAULT_PUBLIC_HOSTS,
    _LOOPBACK_HOSTS,
    _TRUSTED_PEER_NETWORKS,
    _is_trusted_peer,
    _public_hostnames,
    _request_host_port,
    client_ip,
    edge_scheme,
)



from edge_rate_limit import (  # noqa: F401
    _edge_rate_limit,
    make_rate_limit_hook,
)


def csp_nonce():
    """Per-request CSP nonce, created lazily so error pages get one too."""
    nonce = g.get("csp_nonce")
    if not nonce:
        nonce = secrets.token_urlsafe(16)
        g.csp_nonce = nonce
    return nonce


def register_edge(app):
    app.before_request(make_rate_limit_hook(app, render_error))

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

    register_error_handlers(app)
