"""Per-address edge request cap: config parse and the request hook.

Extracted from edge.py (track OP). edge re-exports both names, so
existing imports through edge keep working; patch this module for
the limiter internals themselves.

The cap is the hidden-cost guard described in edge.py: a blunt
per-address request limit that runs in the app because the shared
Caddy has no rate-limit plugin and no CDN or WAF sits in front yet.
It is deliberately generous; the expensive paths (checker, login,
ingest, fetch, webhook, mail) carry their own much lower hard caps.
DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE overrides the default and 0
disables it for a local load test. Static assets, the favicon, and
/healthz are exempt so page loads and healthchecks never trip it.

The hook receives edge.render_error as a parameter rather than
importing edge, which would be a cycle; register_edge passes the
identical function object, so the 429 page is unchanged. client_ip
is imported from edge_peer, its canonical home, and is the identical
object edge re-exports.
"""

import collections
import hashlib
import os
import threading
import time

from flask import g, request

from edge_peer import client_ip


def _edge_rate_limit(app):
    raw = app.config.get("EDGE_RATE_LIMIT_PER_MINUTE")
    if raw is None:
        raw = os.environ.get(
            "DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE", "1800")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 1800


def make_rate_limit_hook(app, render_error):
    rate_lock = threading.Lock()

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

    return _rate_limit
