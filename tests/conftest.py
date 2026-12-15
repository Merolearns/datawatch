"""Suite-wide test setup.

Password hashing runs at the production PBKDF2 cost (600,000
iterations) by default, and hundreds of tests register or log in
users, so hashing alone pushed the suite past the CI job timeout.
Tests do not need production hashing cost: lower the iteration
count for the whole session. The few tests that pin the real
production count restore it explicitly with monkeypatch (see
tests/test_gate_must_fixes.py). Production code and defaults are
unchanged; this only affects the test process.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth  # noqa: E402

auth.ITERATIONS = 1_000
