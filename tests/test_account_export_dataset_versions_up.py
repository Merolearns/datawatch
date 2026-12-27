"""Track UP pins: the contract versions list of the account
export per-dataset section lives in the
account_export_dataset_versions leaf, re-exported by
account_export_dataset with identity at every hop. The
resident section builder calls the leaf through the
_export_versions global in its own namespace, so patching
that name on account_export_dataset governs the resident
call, while patching the name on the leaf does not rebind
the resident. Caps are read through export_caps, which
stays canonical for patching. The moved function pickles
under the account_export_dataset_versions path, which did
not exist before; no application module uses pickle at
runtime.
"""

import json
import pickle
import sqlite3
import subprocess
import sys

import account_export
import account_export_dataset
import account_export_dataset_versions
import export_caps
import store
import store_init

_LEAF = account_export_dataset_versions._export_versions


def _versions_conn(tmp_path, rows=4):
    conn = sqlite3.connect(str(tmp_path / "v.db"))
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE contract_versions ("
        " id INTEGER PRIMARY KEY, dataset_id INTEGER,"
        " version_no INTEGER, created_at TEXT,"
        " change_summary TEXT, contract_json TEXT)"
    )
    for no in range(1, rows + 1):
        conn.execute(
            "INSERT INTO contract_versions"
            " (dataset_id, version_no, created_at,"
            " change_summary, contract_json)"
            " VALUES (?, ?, ?, ?, ?)",
            (7, no, "2026-06-0%dT00:00:00Z" % no,
             "summary %d" % no,
             json.dumps({"columns": [{"name": "c%d" % no}]})),
        )
    conn.commit()
    return conn


def _no_range(_column):
    return "", ()


def _zero_offset(_name):
    return 0


def test_versions_identity_at_resident_hop():
    assert account_export_dataset._export_versions is _LEAF


def test_versions_module_home():
    assert _LEAF.__module__ == "account_export_dataset_versions"
    assert (account_export_dataset._export_dataset.__module__
            == "account_export_dataset")


def test_versions_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import account_export_dataset_versions\n"
        "bad = [m for m in ('account_export_dataset',"
        " 'account_export_sections', 'account_export',"
        " 'store') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_versions_import_orders_subprocess():
    for code in (
        "import account_export_dataset_versions\n"
        "import account_export_dataset\n"
        "assert account_export_dataset._export_versions is"
        " account_export_dataset_versions._export_versions\n",
        "import account_export_dataset\n"
        "import account_export_dataset_versions\n"
        "assert account_export_dataset._export_versions is"
        " account_export_dataset_versions._export_versions\n",
    ):
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_versions_pickle_by_leaf_path():
    blob = pickle.dumps(_LEAF, protocol=2)
    assert pickle.loads(blob) is _LEAF


def test_versions_direct_round_trip_oldest_first(tmp_path):
    conn = _versions_conn(tmp_path)
    versions, total, budget = _LEAF(
        conn, 7, _no_range, _zero_offset, 10)
    assert [v["version_no"] for v in versions] == [1, 2, 3, 4]
    assert total == 4
    assert budget == 6
    assert versions[0] == {
        "version_no": 1,
        "created_at": "2026-06-01T00:00:00Z",
        "change_summary": "summary 1",
        "contract": {"columns": [{"name": "c1"}]},
    }
    conn.close()


def test_versions_cap_read_through_export_caps(tmp_path,
                                                monkeypatch):
    conn = _versions_conn(tmp_path)
    monkeypatch.setattr(
        export_caps, "EXPORT_MAX_VERSIONS_PER_DATASET", 2)
    versions, total, budget = _LEAF(
        conn, 7, _no_range, _zero_offset, 10)
    assert [v["version_no"] for v in versions] == [3, 4]
    assert total == 4
    assert budget == 8
    conn.close()


def test_versions_budget_caps_page(tmp_path):
    conn = _versions_conn(tmp_path)
    versions, total, budget = _LEAF(
        conn, 7, _no_range, _zero_offset, 1)
    assert [v["version_no"] for v in versions] == [4]
    assert total == 4
    assert budget == 0
    conn.close()


def test_versions_ranged_filter_applies_to_count_and_page(
        tmp_path):
    conn = _versions_conn(tmp_path)

    def ranged(_column):
        return " AND created_at >= ?", ("2026-06-03T00:00:00Z",)

    versions, total, budget = _LEAF(
        conn, 7, ranged, _zero_offset, 10)
    assert [v["version_no"] for v in versions] == [3, 4]
    assert total == 2
    assert budget == 8
    conn.close()


def test_versions_offset_skips_newest(tmp_path):
    conn = _versions_conn(tmp_path)
    versions, total, budget = _LEAF(
        conn, 7, _no_range, lambda _name: 1, 10)
    assert [v["version_no"] for v in versions] == [1, 2, 3]
    assert total == 4
    assert budget == 7
    conn.close()


def _seeded_export_db(tmp_path):
    db = str(tmp_path / "full.db")
    store_init.init_db(db)
    uid = store.create_user(db, "upuser", "x" * 20)
    did = store.create_dataset(
        db, uid, "UP DS", {"columns": [{"name": "amount"}]})
    conn = sqlite3.connect(db)
    for no, stamp, summary in [
        (2, "2026-06-02T00:00:00Z", "second"),
        (3, "2026-06-03T00:00:00Z", "third"),
    ]:
        conn.execute(
            "INSERT INTO contract_versions (dataset_id,"
            " version_no, contract_json, change_summary,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (did, no,
             json.dumps({"columns": [{"name": "v%d" % no}]}),
             summary, stamp))
    conn.commit()
    conn.close()
    return db, uid, did


def test_versions_full_export_round_trip(tmp_path):
    db, uid, _did = _seeded_export_db(tmp_path)
    data = account_export.export_account(db, uid)
    entry = data["datasets"][0]
    assert [v["version_no"] for v in
            entry["contract_versions"]] == [1, 2, 3]
    assert entry["contract_versions_total"] == 3
    assert entry["contract_versions_included"] == 3
    assert entry["contract_versions_truncated"] is False
    assert entry["contract_versions"][2]["change_summary"] \
        == "third"
    assert entry["contract_versions"][2]["contract"] == {
        "columns": [{"name": "v3"}]}


def test_versions_resident_patch_governs_export(tmp_path,
                                                monkeypatch):
    db, uid, _did = _seeded_export_db(tmp_path)
    calls = []
    original = account_export_dataset._export_versions

    def recording(*args):
        calls.append(args)
        return original(*args)

    monkeypatch.setattr(
        account_export_dataset, "_export_versions", recording)
    data = account_export.export_account(db, uid)
    assert len(calls) == 1
    assert data["datasets"][0]["contract_versions_total"] == 3


def test_versions_leaf_patch_does_not_rebind_resident(
        tmp_path, monkeypatch):
    db, uid, _did = _seeded_export_db(tmp_path)

    def fake(*_args):
        raise AssertionError("leaf patch reached the resident")

    monkeypatch.setattr(
        account_export_dataset_versions, "_export_versions",
        fake)
    data = account_export.export_account(db, uid)
    assert data["datasets"][0]["contract_versions_total"] == 3
