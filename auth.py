import functools
import hashlib
import hmac
import os

from flask import jsonify, redirect, request, session, url_for

# OWASP guidance for PBKDF2-HMAC-SHA256. The iteration count is stored
# in each hash so it can be raised again later; older hashes verify at
# their stored count and are rehashed on the next successful login.
ITERATIONS = 600_000
LEGACY_ITERATIONS = 200_000


def _pbkdf2(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    hash_bytes = _pbkdf2(password, salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${hash_bytes.hex()}"


def _parse_stored(stored: str):
    """(iterations, salt, expected) or None for a malformed hash.

    The original format had no iteration field; those hashes were
    made at LEGACY_ITERATIONS."""
    parts = stored.split("$")
    if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
        try:
            iterations = int(parts[1])
        except ValueError:
            return None
        if iterations <= 0:
            return None
        salt_hex, hash_hex = parts[2], parts[3]
    elif len(parts) == 3 and parts[0] == "pbkdf2_sha256":
        iterations = LEGACY_ITERATIONS
        salt_hex, hash_hex = parts[1], parts[2]
    else:
        return None
    try:
        return iterations, bytes.fromhex(salt_hex), bytes.fromhex(hash_hex)
    except ValueError:
        return None


def needs_rehash(stored: str) -> bool:
    parsed = _parse_stored(stored)
    return parsed is None or parsed[0] < ITERATIONS


def verify_password(password: str, stored: str) -> bool:
    parsed = _parse_stored(stored)
    if parsed is None:
        # Malformed stored hash: burn the same work as a real verify
        # so this path is not a timing signal either.
        _pbkdf2(password, b"\x00" * 16, ITERATIONS)
        return False
    iterations, salt, expected = parsed
    computed = _pbkdf2(password, salt, iterations)
    if iterations < ITERATIONS:
        # Pad legacy verifies to current cost so response time does
        # not reveal which accounts still hold an old hash.
        _pbkdf2(password, salt, ITERATIONS - iterations)
    return hmac.compare_digest(computed, expected)


# Verified against when the username does not exist, so a missing
# account costs the same PBKDF2 work as a wrong password and login
# timing does not reveal which usernames are registered. The salt and
# password are random per process; the result is always discarded.
# Built lazily so importing this module stays cheap.
_dummy_hash = None


def verify_dummy(password: str) -> None:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password(os.urandom(32).hex())
    verify_password(password, _dummy_hash)


NEW_PASSWORD_ERROR = "New password must be at least 8 characters, with a maximum of 256 characters and 1,024 UTF-8 bytes."


def valid_new_password(password):
    return 8 <= len(password) <= 256 and len(password.encode("utf-8")) <= 1024


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "login required"}), 401
            # Preserve the return path so an expired session lands
            # back where the owner was (the builder draft itself is
            # kept in the browser; see static/builder-draft.js).
            if request.method == "GET":
                return redirect(
                    url_for("login", next=request.full_path.rstrip("?")))
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped
