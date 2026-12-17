"""Shared recurring helpers (track GG).

The database handle, login guard, ownership checks, CSV safety,
no-store headers, the key rate limiter, and the invalid-token
throttle were defined in recurring.py and are used by both the
remaining recurring routes and the extracted share links. They
live here once so neither module imports the other. recurring
re-exports every name; recurring_helpers is canonical for
patching these helpers.
"""

import collections
import functools
import math
import threading
import time
import unicodedata

from flask import abort, current_app, redirect, session, url_for

import regex

import store
import timeutil


def _db():
    return current_app.config["DB_PATH"]


def _login_required(view):
    # Same behavior as app.login_required; app.py imports this module, so
    # importing it back would be circular.
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def _owned_dataset(dataset_id):
    dataset = store.get_dataset(_db(), dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    return dataset


def _owned_run(run_id):
    run = store.get_run(_db(), run_id)
    if run is None:
        abort(404)
    _owned_dataset(run["dataset_id"])
    return run


_CSV_IGNORABLE = regex.compile(r"[\p{White_Space}\p{Cc}\p{Cf}\p{Default_Ignorable_Code_Point}]")


def _csv_safe(value):
    if isinstance(value, str):
        for char in unicodedata.normalize("NFKC", value):
            if char in "=+-@\t\r\n\v\f":
                return "'" + value
            if not _CSV_IGNORABLE.fullmatch(char):
                break
    return value


def _now():
    return timeutil.utc_now()


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Pragma"] = "no-cache"
    return resp



class KeyRateLimiter:
    """Sliding one-hour window per API key, in memory.

    shortcut: per-process state, sound only with the single gunicorn worker
    the Dockerfile runs; move to a shared store if workers are added.
    """

    def __init__(self, limit=60, window=3600, max_tracked=10000):
        self.limit, self.window, self.max_tracked = limit, window, max_tracked
        self._hits = {}
        self._lock = threading.Lock()

    def hit(self, key_id, now=None):
        """Record a request. Returns None if allowed, else seconds to wait."""
        with self._lock:
            now = time.monotonic() if now is None else now
            hits = self._hits.get(key_id)
            if hits is None:
                if len(self._hits) >= self.max_tracked:
                    oldest_expiry = min(
                        tracked[-1] + self.window for tracked in self._hits.values()
                    )
                    if oldest_expiry > now:
                        return max(1, math.ceil(oldest_expiry - now))
                    self._hits = {
                        ident: tracked for ident, tracked in self._hits.items()
                        if tracked[-1] > now - self.window
                    }
                hits = self._hits[key_id] = collections.deque()
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(1, math.ceil(hits[0] + self.window - now))
            hits.append(now)
            return None


def _invalid_attempt(kind):
    limit = current_app.config.get("INVALID_TOKEN_LIMIT", 60)
    window = current_app.config.get("INVALID_TOKEN_WINDOW", 900)
    limiter = current_app.extensions.setdefault(
        f"invalid_{kind}_limiter", KeyRateLimiter(limit=limit, window=window, max_tracked=1)
    )
    return limiter.hit(kind)
