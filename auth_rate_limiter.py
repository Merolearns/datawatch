"""Login rate limiter (track LX).

Extracted verbatim from auth_routes.py: the in-memory failure
counter that locks a key after a run of failed logins inside a
15-minute window. auth_routes re-exports LoginRateLimiter, and
app re-exports it from auth_routes, so callers are unchanged.
This module is canonical for patching LoginRateLimiter; it never
imports auth_routes or app.
"""

import threading
import time
from collections import deque


class LoginRateLimiter:
    # In-memory and keyed by design: state resets on restart and
    # is per-process, which is sound only because the Dockerfile runs a
    # single gunicorn worker. Tracked keys are capped so a flood of
    # distinct keys cannot grow the map without bound. One instance
    # keys on (username, client IP) pairs, another on client IPs.
    def __init__(self, max_tracked=10000, limit=5):
        self._failures = {}
        self._lock = threading.Lock()
        self._max_tracked = max_tracked
        self._limit = limit

    def _prune(self, username, now):
        failures = self._failures.get(username)
        if failures is not None:
            while failures and failures[0] <= now - 900:
                failures.popleft()
            if not failures:
                del self._failures[username]
        return failures

    def is_locked(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            return failures is not None and len(failures) >= self._limit

    def record_failure(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            if failures:
                # Already locked: extra failures must not extend the lock
                # or grow the deque.
                if len(failures) < self._limit:
                    failures.append(now)
                return
            while len(self._failures) >= self._max_tracked:
                # Evict the oldest-inserted entry to stay bounded.
                del self._failures[next(iter(self._failures))]
            self._failures[username] = deque([now])

    def reset(self, username):
        with self._lock:
            self._failures.pop(username, None)
