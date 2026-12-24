"""Track OT pins: create-token claim storage leaf.

_claim_create_token and _record_create_token moved verbatim
from create_tokens into create_token_claims; create_tokens
re-exports both and secret_tokens re-exports them onward.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import create_token_claims
import dbconn
import create_tokens
import secret_tokens
import store


def test_identity_across_chain():
    assert create_tokens._claim_create_token is (
        create_token_claims._claim_create_token)
    assert create_tokens._record_create_token is (
        create_token_claims._record_create_token)
    assert secret_tokens._claim_create_token is (
        create_token_claims._claim_create_token)
    assert secret_tokens._record_create_token is (
        create_token_claims._record_create_token)
    assert store._claim_create_token is (
        create_token_claims._claim_create_token)
    assert store._record_create_token is (
        create_token_claims._record_create_token)


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys; sys.path.insert(0, '.');"
        "import create_token_claims;"
        "bad = [m for m in ('create_tokens', 'secret_tokens',"
        " 'store') if m in sys.modules];"
        "sys.exit(1 if bad else 0)")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(__file__).rsplit("/tests/", 1)[0],
        capture_output=True)
    assert result.returncode == 0


def test_pickle_by_leaf_path_and_old_path():
    payload = pickle.dumps(create_token_claims._claim_create_token)
    assert pickle.loads(payload) is (
        create_token_claims._claim_create_token)
    old = b"ccreate_tokens\n_claim_create_token\n."
    assert pickle.loads(old) is (
        create_token_claims._claim_create_token)
    old_record = b"ccreate_tokens\n_record_create_token\n."
    assert pickle.loads(old_record) is (
        create_token_claims._record_create_token)


def _conn(tmp_path):
    conn = dbconn.connect(str(tmp_path / "claims.db"))
    conn.execute(
        "CREATE TABLE datasets ("
        "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL)")
    conn.execute(
        "INSERT INTO datasets (id, user_id) VALUES (7, 42)")
    return conn


def test_claim_round_trip(tmp_path):
    conn = _conn(tmp_path)
    claim = create_token_claims._claim_create_token
    record = create_token_claims._record_create_token
    # Unclaimed token: no row yet.
    assert claim(conn, 42, "tok-a", "fp-1") is None
    record(conn, 42, "tok-a", 7, "fp-1")
    # Identical retry replays to the same dataset.
    assert claim(conn, 42, "tok-a", "fp-1") == (7, "replay")
    # Candidate list form also replays.
    assert claim(conn, 42, "tok-a", ["fp-x", "fp-1"]) == (
        7, "replay")
    # Changed payload is a mismatch, never a second create.
    assert claim(conn, 42, "tok-a", "fp-2") == (7, "mismatch")
    # A claim for another kind is a mismatch.
    assert claim(conn, 42, "tok-a", "fp-1", kind="clone") == (
        7, "mismatch")
    conn.close()


def test_claim_gone_and_expired(tmp_path):
    conn = _conn(tmp_path)
    claim = create_token_claims._claim_create_token
    record = create_token_claims._record_create_token
    assert claim(conn, 42, "tok-b", None) is None
    record(conn, 42, "tok-b", 7, None)
    conn.execute("DELETE FROM datasets WHERE id = 7")
    assert claim(conn, 42, "tok-b", None) == (7, "gone")
    conn.execute(
        "INSERT INTO datasets (id, user_id) VALUES (7, 42)")
    old = (datetime.now(timezone.utc)
           - timedelta(days=8)).isoformat()
    conn.execute(
        "UPDATE builder_create_tokens SET created_at = ?",
        (old,))
    assert claim(conn, 42, "tok-b", None) == (7, "expired")
    conn.close()
