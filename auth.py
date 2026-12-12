import hashlib
import hmac
import os

ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    hash_bytes = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        ITERATIONS,
    )
    return f"pbkdf2_sha256${salt.hex()}${hash_bytes.hex()}"


def verify_password(password: str, stored: str) -> bool:
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False

    salt_hex, hash_hex = parts[1], parts[2]
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False

    computed = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        ITERATIONS,
    )
    return hmac.compare_digest(computed, expected)


NEW_PASSWORD_ERROR = "New password must be at least 8 characters, with a maximum of 256 characters and 1,024 UTF-8 bytes."


def valid_new_password(password):
    return 8 <= len(password) <= 256 and len(password.encode("utf-8")) <= 1024
