"""Track CT: CI speed guard.

tests/conftest.py lowers PBKDF2 iterations for the test session so
hundreds of register/login tests stop paying production hashing
cost. These tests pin both sides: the lowered value really reaches
hashing in this process, and the production default in a fresh
interpreter (no conftest) is still 600,000.
"""

import subprocess
import sys
from pathlib import Path

import auth

ROOT = Path(__file__).resolve().parent.parent


def test_test_session_hashing_is_cheap():
    stored = auth.hash_password("password123")
    assert stored.split("$")[1] == "1000"
    assert auth.verify_password("password123", stored) is True


def test_production_default_iterations_unchanged():
    done = subprocess.run(
        [sys.executable, "-c",
         "import auth; print(auth.ITERATIONS)"],
        cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0
    assert done.stdout.strip() == "600000"
