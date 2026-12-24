"""Public share access helpers (track OW).

Extracted verbatim from share_links.py: the public response
wrapper, the token-to-run lookup, and the unavailable response
used by both the public share page and its CSV downloads.
Share tokens are stored only as SHA-256 hashes; an unknown,
expired, or revoked token resolves to no run here, and the
caller renders the unavailable response. share_links
re-exports every name here, so callers and the recurring
re-export chain are unchanged. share_access is canonical for
patching these helpers; rebinding a name on share_links does
not affect calls made from inside this module.
"""

from flask import Response, render_template

import store
from recurring_helpers import _db, _invalid_attempt, _no_store


def _public(resp, status=200):
    resp = Response(resp, status=status) if isinstance(resp, str) else resp
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(resp)


def _shared_run(token):
    link = store.get_active_share_link(_db(), token)
    if link is None:
        return None, None
    return link, store.get_run(_db(), link["run_id"])


def _unavailable(*, invalid_token=False):
    retry_after = _invalid_attempt("share") if invalid_token else None
    if retry_after:
        response = _public("Too many unavailable share link requests. Try again later.", 429)
        response.headers["Retry-After"] = str(retry_after)
        return response
    return _public(render_template("share_unavailable.html"), 404)
