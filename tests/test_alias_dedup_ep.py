"""Track EP: leaf alias dedup pins.

Before EP, six modules each defined a one-line _connect wrapper
around dbconn.connect and five defined a one-line _utc_now wrapper
around timeutil.utc_now_iso. The wrappers are now direct aliases of
the canonical helpers, so identity holds across modules and patching
the canonical helper is the single seam.
"""

import acks
import audit
import dbconn
import group_rename
import reauth
import signing
import store
import timeutil


def test_connect_alias_identity():
    for module in (acks, group_rename, reauth, signing, store):
        assert module._connect is dbconn.connect


def test_utc_now_alias_identity():
    for module in (acks, audit, group_rename, signing, store):
        assert module._utc_now is timeutil.utc_now_iso


def test_alias_round_trip(tmp_path):
    db = str(tmp_path / "ep.db")
    with store._connect(db) as conn:
        conn.execute("CREATE TABLE t (x TEXT)")
        conn.execute("INSERT INTO t VALUES (?)", (store._utc_now(),))
    with acks._connect(db) as conn:
        value = conn.execute("SELECT x FROM t").fetchone()[0]
    assert value.endswith("+00:00")
    assert signing._utc_now().endswith("+00:00")
