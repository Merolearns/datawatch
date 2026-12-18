"""Public info pages and canonical-origin helpers (track IQ).

Extracted from checker_routes.py: public_base and its allowlist
constants, the public-base context processor body, the sitemap URL
list, and the api docs, accessibility, changelog, robots, and
sitemap views. checker_routes registers the routes on its blueprint
in their original position and re-exports every name here, so
existing callers are unchanged. public_pages is canonical for
patching these helpers. Importing this module alone registers
nothing; checker_routes is the registration entry point.
"""

import os
import re
from urllib.parse import urlsplit

from flask import Response, current_app, render_template, request
from markupsafe import escape

import changelog
import engine
from checker_templates import TEMPLATES
from examples import EXAMPLES


_DEFAULT_PUBLIC_HOSTS = "datawatch.40.160.149.104.nip.io,localhost,127.0.0.1"
_PUBLIC_HOSTNAME = r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.?"


def public_base():
    """Canonical origin for public URLs, without a trailing slash.

    Caddy terminates TLS, so request.url_root says http. Forwarded headers
    are deliberately not trusted. DATAWATCH_BASE_URL (for example
    https://datawatch.example) wins when it is a valid http(s) origin;
    otherwise use DATAWATCH_URL_SCHEME (default https) and an allowlisted host.
    """
    base = os.environ.get("DATAWATCH_BASE_URL", "").strip().rstrip("/")
    if base:
        try:
            parts = urlsplit(base)
            if (
                parts.scheme in ("http", "https")
                and parts.hostname
                and parts.username is None
                and not (parts.path or parts.query or parts.fragment)
                and not any(char.isspace() or ord(char) < 32 for char in base)
                and "\\" not in parts.netloc
                and (parts.port is None or parts.port > 0)
            ):
                return base
        except ValueError:
            pass
        current_app.logger.warning("event=invalid_base_url")
    scheme = os.environ.get("DATAWATCH_URL_SCHEME", "https").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "https"
    configured = os.environ.get("DATAWATCH_ALLOWED_HOSTS", _DEFAULT_PUBLIC_HOSTS)
    allowed = [
        host for entry in configured.split(",")
        if re.fullmatch(_PUBLIC_HOSTNAME, host := entry.strip().lower())
    ] or _DEFAULT_PUBLIC_HOSTS.split(",")
    host = request.headers.get("Host") or request.host
    hostname, separator, port = host.lower().partition(":")
    valid_port = not separator or (
        re.fullmatch(r"[0-9]{1,5}", port) and 0 < int(port) <= 65535
    )
    if hostname in allowed and valid_port:
        return f"{scheme}://{host}"
    fallback = next(
        (host for host in allowed if host.rstrip(".") not in ("localhost", "127.0.0.1")),
        allowed[0],
    )
    return f"{scheme}://{fallback}"


def _public_base_context():
    return {
        "public_base": public_base,
        "describe_cross_rule": engine.describe_cross_rule,
    }


def _public_urls():
    root = public_base()
    return [
        root + p
        for p in (
            "/",
            "/check",
            *(f"/check/{s}" for s in TEMPLATES),
            "/examples",
            *(f"/examples/{s}" for s in EXAMPLES),
            "/api-docs",
            "/changelog",
            "/privacy",
            "/terms",
            "/accessibility",
            "/beta-terms",
            "/account-help",
        )
    ]


def api_docs():
    return render_template(
        "api_docs.html", canonical_url=public_base() + "/api-docs"
    )


def accessibility_page():
    return render_template(
        "accessibility.html",
        canonical_url=public_base() + "/accessibility",
    )


def changelog_page():
    return render_template(
        "changelog.html",
        entries=changelog.ENTRIES,
        canonical_url=public_base() + "/changelog",
    )


def robots():
    body = f"User-agent: *\nAllow: /\nSitemap: {public_base()}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


def sitemap():
    urls = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in _public_urls())
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'
    )
    return Response(body, mimetype="application/xml")

