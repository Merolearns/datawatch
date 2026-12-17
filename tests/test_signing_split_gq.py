"""Track GQ pins: signing secret encryption leaf module."""

import subprocess
import sys

import signing
import signing_crypto
import store

NAMES = [
    "_EPHEMERAL_SIGNING_SALT",
    "_signing_keys",
    "_signing_keystream",
    "_encrypt_signing_secret",
    "_decrypt_signing_secret",
    "signing_secret_fingerprint",
]


def test_identity_across_signing_store_leaf():
    for name in NAMES:
        assert getattr(signing, name) is getattr(
            signing_crypto, name)
        assert getattr(store, name) is getattr(
            signing_crypto, name)


def test_leaf_imports_without_signing():
    code = (
        "import sys; import signing_crypto; "
        "assert 'signing' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_encrypt_decrypt_round_trip():
    stored = signing_crypto._encrypt_signing_secret(
        "whsec_example", 7)
    assert stored.startswith("v1.")
    assert "whsec_example" not in stored
    assert signing_crypto._decrypt_signing_secret(
        stored, 7) == "whsec_example"
    # AAD binds dataset and slot: transplants refuse.
    assert signing_crypto._decrypt_signing_secret(
        stored, 8) is None
    assert signing_crypto._decrypt_signing_secret(
        stored, 7, slot="previous") is None
    assert signing_crypto._decrypt_signing_secret(
        "not-a-secret", 7) is None


def test_fingerprint_and_keys_round_trip():
    fingerprint = signing_crypto.signing_secret_fingerprint(
        "whsec_example")
    assert len(fingerprint) == 12
    assert fingerprint == (
        signing.signing_secret_fingerprint("whsec_example"))
    enc_key, mac_key = signing_crypto._signing_keys()
    assert len(enc_key) == 32
    assert len(mac_key) == 32
    assert enc_key != mac_key
    stream = signing_crypto._signing_keystream(
        enc_key, b"n" * 16, 40)
    assert len(stream) == 40
