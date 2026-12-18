"""Track KO pins: JSON key pre-scan extracted to json_key_precheck."""

import subprocess
import sys

import pytest

import engine
import json_key_precheck
import json_parsers
import parsers

NAMES = (
    "JSON_PRECHECK_MIN_BYTES",
    "JSON_SEGMENT_TRIGGER",
    "_JSON_TOKEN_RE",
    "_json_exact_key_scan",
    "_json_key_precheck",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(json_key_precheck, name)
        assert getattr(json_parsers, name) is leaf, name
        assert getattr(parsers, name) is leaf, name
        assert getattr(engine, name) is leaf, name


def test_leaf_isolation():
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import json_key_precheck; "
            "assert 'json_parsers' not in sys.modules; "
            "assert 'parsers' not in sys.modules; "
            "assert 'engine' not in sys.modules; print('ok')",
        ],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_precheck_round_trip():
    # Small bodies skip the scan entirely.
    json_key_precheck._json_key_precheck(b'{"a": 1}', "JSON", 1, 1)
    # Oversize body with too many keys is refused by the exact scan.
    big = b"[" + b",".join(b'{"a": 1, "b": 2}' for _ in range(6000)) + b"]"
    assert len(big) > json_key_precheck.JSON_PRECHECK_MIN_BYTES
    with pytest.raises(ValueError, match="keys"):
        json_key_precheck._json_key_precheck(big, "JSON", 100, 100000)
    # Same shape under budget passes.
    json_key_precheck._json_key_precheck(big, "JSON", 100000, 100000)


def test_exact_scan_round_trip():
    # Braces and colons inside string values never count.
    data = b'[{"a": "{\\"x\\": 1}", "b": 2}]'
    json_key_precheck._json_exact_key_scan(data, "JSON", 10, 10)
    with pytest.raises(ValueError, match="scanned rows"):
        json_key_precheck._json_exact_key_scan(b"[{},{},{}]", "JSON", 100, 2)
    with pytest.raises(ValueError, match="keys"):
        json_key_precheck._json_exact_key_scan(
            b'[{"a":1,"b":2,"c":3}]', "JSON", 2, 10
        )
    # Malformed structure stops the scan without refusing.
    json_key_precheck._json_exact_key_scan(b"}", "JSON", 0, 0)
