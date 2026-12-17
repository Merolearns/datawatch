"""Webhook signing secret encryption (track GQ split).

Extracted verbatim from signing.py: key derivation, the
encrypt-then-MAC storage format, and the identification
fingerprint. signing re-exports every name here so existing
callers are unchanged. Standard library only. This module is
canonical for patching the crypto helpers.
"""

import base64
import hashlib
import hmac
import os
import secrets


_EPHEMERAL_SIGNING_SALT = secrets.token_bytes(32)


def _signing_keys():
    """Separate encryption and MAC subkeys (track DA
    review), domain-separated from every other use of
    the app secret."""
    secret = os.environ.get("DATAWATCH_SECRET", "")
    root = (secret.encode("utf-8") if secret
            else _EPHEMERAL_SIGNING_SALT)
    derive = lambda label: hmac.new(
        root, label, hashlib.sha256).digest()
    return (
        derive(b"datawatch/webhook-signing-encryption/key/v1"),
        derive(b"datawatch/webhook-signing-mac/key/v1"),
    )


def _signing_keystream(key, nonce, length):
    out = b""
    counter = 0
    while len(out) < length:
        out += hmac.new(
            key, b"stream" + nonce
            + counter.to_bytes(4, "big"),
            hashlib.sha256).digest()
        counter += 1
    return out[:length]


def _encrypt_signing_secret(raw, dataset_id,
                            slot="current"):
    enc_key, mac_key = _signing_keys()
    nonce = secrets.token_bytes(16)
    plain = raw.encode("utf-8")
    stream = _signing_keystream(enc_key, nonce, len(plain))
    cipher = bytes(a ^ b for a, b in zip(plain, stream))
    # AAD binds the ciphertext to its dataset and slot
    # (track DC review), so a row transplanted to
    # another dataset, or a previous secret swapped
    # into the current slot, cannot decrypt.
    mac = hmac.new(
        mac_key,
        b"mac" + str(dataset_id).encode("ascii")
        + b"." + slot.encode("ascii")
        + b"." + nonce + cipher,
        hashlib.sha256).digest()
    encode = lambda part: base64.urlsafe_b64encode(
        part).decode("ascii").rstrip("=")
    return ".".join(
        ("v1", encode(nonce), encode(cipher), encode(mac)))


def _decrypt_signing_secret(stored, dataset_id,
                            slot="current"):
    try:
        version, nonce_s, cipher_s, mac_s = stored.split(".")
        if version != "v1":
            return None
        decode = lambda part: base64.urlsafe_b64decode(
            part + "=" * (-len(part) % 4))
        nonce, cipher, mac = (
            decode(nonce_s), decode(cipher_s), decode(mac_s))
    except (ValueError, AttributeError):
        return None
    enc_key, mac_key = _signing_keys()
    candidates = [
        b"mac" + str(dataset_id).encode("ascii")
        + b"." + slot.encode("ascii")
        + b"." + nonce + cipher]
    if slot == "current":
        # Secrets stored before slot binding (track
        # DA) carry dataset-only AAD; they still
        # decrypt as current and gain slot binding
        # at the next rotation.
        candidates.append(
            b"mac" + str(dataset_id).encode("ascii")
            + b"." + nonce + cipher)
    if not any(hmac.compare_digest(
            mac,
            hmac.new(mac_key, material,
                     hashlib.sha256).digest())
            for material in candidates):
        return None
    stream = _signing_keystream(enc_key, nonce, len(cipher))
    try:
        return bytes(
            a ^ b for a, b in zip(cipher, stream)
        ).decode("utf-8")
    except UnicodeDecodeError:
        return None


def signing_secret_fingerprint(raw):
    return hashlib.sha256(
        raw.encode("utf-8")).hexdigest()[:12]
