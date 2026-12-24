"""Track RG pins: builder dry run leaf (group_rename_dry_run).

The dry run group (_latest_run_row and dry_run_latest) moved from
group_rename into group_rename_dry_run. group_rename re-exports
both names and store re-exports them onward, so every caller keeps
the identical objects. These pins lock the identity chain, the
module home, leaf isolation, pickle paths in both directions, and
the three dry run states against a real database.
"""

import pickle
import subprocess
import sys

import dbconn
import group_rename
import group_rename_dry_run as leaf
import group_rename_transitions
import store
import store_init

CONTRACT = {"columns": [{"name": "name", "type": "string"}], "cross_rules": []}


def _make_db(tmp_path):
    db_path = str(tmp_path / "rg.db")
    store_init.init_db(db_path)
    return db_path


def _add_run(db_path, source_text, created_at):
    with dbconn.connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO runs (dataset_id, filename, score, errors,"
            " warnings, acknowledged_warnings, total_rows, checks_run,"
            " created_at, column_stats_json, source_csv_text) VALUES"
            " (1, 'a.csv', 100.0, 0, 0, 0, 1, 1, ?, '{}', ?)",
            (created_at, source_text),
        )
        conn.commit()
        return cur.lastrowid


def test_reexport_identity_group_rename():
    assert group_rename.dry_run_latest is leaf.dry_run_latest
    assert group_rename._latest_run_row is leaf._latest_run_row


def test_reexport_identity_store():
    assert store.dry_run_latest is leaf.dry_run_latest
    assert store._latest_run_row is leaf._latest_run_row


def test_module_home():
    assert leaf.dry_run_latest.__module__ == "group_rename_dry_run"
    assert leaf._latest_run_row.__module__ == "group_rename_dry_run"


def test_alias_identity():
    assert leaf.active_group_aliases is (
        group_rename_transitions.active_group_aliases
    )
    assert leaf.active_group_aliases is group_rename.active_group_aliases


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import group_rename_dry_run; "
        "sys.exit(1 if 'group_rename' in sys.modules "
        "or 'store' in sys.modules else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_leaf_path():
    for fn in (leaf._latest_run_row, leaf.dry_run_latest):
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_pickle_old_path_resolves():
    row_payload = b"\x80\x04\x8c\x0cgroup_rename\x8c\x0f_latest_run_row\x93."
    dry_payload = b"\x80\x04\x8c\x0cgroup_rename\x8c\x0edry_run_latest\x93."
    assert pickle.loads(row_payload) is leaf._latest_run_row
    assert pickle.loads(dry_payload) is leaf.dry_run_latest


def test_round_trip_no_run(tmp_path):
    db_path = _make_db(tmp_path)
    assert leaf.dry_run_latest(db_path, 1, CONTRACT) == {"state": "no_run"}


def test_round_trip_source_missing(tmp_path):
    db_path = _make_db(tmp_path)
    run_id = _add_run(db_path, None, "2026-12-24T00:00:00Z")
    result = leaf.dry_run_latest(db_path, 1, CONTRACT)
    assert result["state"] == "source_missing"
    assert result["actual"]["run_id"] == run_id
    assert result["actual"]["filename"] == "a.csv"


def test_round_trip_ok(tmp_path):
    db_path = _make_db(tmp_path)
    run_id = _add_run(db_path, "name\nx\n", "2026-12-24T00:00:00Z")
    result = leaf.dry_run_latest(db_path, 1, CONTRACT)
    assert result["state"] == "ok"
    assert result["actual"]["run_id"] == run_id
    assert result["preview"]["total_rows"] == 1


def test_latest_run_row_picks_latest(tmp_path):
    db_path = _make_db(tmp_path)
    _add_run(db_path, None, "2026-12-24T00:00:00Z")
    second = _add_run(db_path, "name\nx\n", "2026-12-24T01:00:00Z")
    with dbconn.connect(db_path) as conn:
        row = leaf._latest_run_row(conn, 1)
    assert row["id"] == second
