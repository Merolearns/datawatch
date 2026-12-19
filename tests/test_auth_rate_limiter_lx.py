"""Track LX pins: the login rate limiter in a leaf module.

LoginRateLimiter moved verbatim from auth_routes.py into
auth_rate_limiter.py: the in-memory failure counter that locks a
key after a run of failed logins inside a 15-minute window.
auth_routes re-exports the class identically, and app re-exports
it from auth_routes, so callers are unchanged. auth_rate_limiter
is canonical for patching LoginRateLimiter.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import app as app_module
import auth_rate_limiter
import auth_routes


def test_class_reexported_identically():
    assert auth_routes.LoginRateLimiter is auth_rate_limiter.LoginRateLimiter
    assert app_module.LoginRateLimiter is auth_rate_limiter.LoginRateLimiter
    assert auth_rate_limiter.LoginRateLimiter.__module__ == "auth_rate_limiter"


def test_leaf_does_not_import_auth_routes_or_app():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import auth_rate_limiter; "
        "assert 'auth_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_lockout_round_trip():
    limiter = auth_rate_limiter.LoginRateLimiter(limit=3)
    key = b"pair-key"
    now = 1000.0
    assert not limiter.is_locked(key, now=now)
    limiter.record_failure(key, now=now)
    limiter.record_failure(key, now=now + 1)
    assert not limiter.is_locked(key, now=now + 2)
    limiter.record_failure(key, now=now + 2)
    assert limiter.is_locked(key, now=now + 3)
    # Failures recorded while locked do not extend the lock.
    limiter.record_failure(key, now=now + 800)
    assert limiter.is_locked(key, now=now + 899)
    assert not limiter.is_locked(key, now=now + 901)
    # Reset clears the key outright.
    limiter.record_failure(key, now=now)
    limiter.reset(key)
    assert not limiter.is_locked(key, now=now)


def test_max_tracked_eviction_round_trip():
    limiter = auth_rate_limiter.LoginRateLimiter(max_tracked=2, limit=5)
    limiter.record_failure(b"a", now=1.0)
    limiter.record_failure(b"b", now=2.0)
    limiter.record_failure(b"c", now=3.0)
    assert len(limiter._failures) == 2
    assert b"a" not in limiter._failures


def test_pickle_by_leaf_and_old_paths():
    cls = auth_rate_limiter.LoginRateLimiter
    assert pickle.loads(pickle.dumps(cls)) is cls
    # A pickle written before the move names auth_routes; it still
    # resolves because auth_routes re-exports the identical class.
    old = b"\x80\x02cauth_routes\nLoginRateLimiter\n."
    assert pickle.loads(old) is cls
