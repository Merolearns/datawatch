"""Track MY pins: the account export truncation rollup in a leaf.

_truncation_summary moved verbatim from account_export_sections.py
into account_export_truncation.py. account_export_sections
re-exports it identically (and account_export through it) so
callers are unchanged; patch the rollup in
account_export_truncation.
"""

import pickle
import subprocess
import sys

import account_export
import account_export_sections
import account_export_truncation
import store


def test_moved_name_reexported_identically():
    leaf = account_export_truncation._truncation_summary
    assert account_export_sections._truncation_summary is leaf
    assert account_export._truncation_summary is leaf


def test_leaf_imports_without_sections_or_store():
    code = (
        "import account_export_truncation, sys; "
        "assert 'account_export_sections' not in sys.modules; "
        "assert 'account_export' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def _dataset(**overrides):
    entry = {
        "id": 7,
        "name": "orders",
        "runs": [],
        "contract_versions_included": 1,
        "contract_versions_total": 1,
        "runs_included": 0,
        "runs_total": 0,
        "webhook_deliveries_included": 0,
        "webhook_deliveries_total": 0,
        "warning_acknowledgements_included": 0,
        "warning_acknowledgements_total": 0,
        "acknowledgement_snapshot_history_included": 0,
        "acknowledgement_snapshot_history_total": 0,
        "acknowledgement_refill_slots_included": 0,
        "acknowledgement_refill_slots_total": 0,
    }
    entry.update(overrides)
    return entry


def test_rollup_round_trip():
    run = {"id": 42, "violations_included": 2, "violations_total": 9}
    dataset = _dataset(
        runs=[run], runs_included=1, runs_total=4,
        contract_versions_included=1, contract_versions_total=3)
    summary = account_export_truncation._truncation_summary(
        [dataset], 5, [], 3, [], 0, [], 0, [], 0,
        lambda name: 1, lambda name: 0)
    by_key = {
        (row["list"], row.get("run_id")): row for row in summary}
    datasets = by_key[("datasets", None)]
    assert datasets["included"] == 1
    assert datasets["total"] == 5
    # "datasets" is a paged list: page fields come from export_caps.
    assert datasets["page"] == 1
    assert datasets["has_more"] is True
    assert datasets["next_page"] == 2
    assert "dataset_id" not in datasets
    events = by_key[("measurement_events", None)]
    assert events["total"] == 3
    # measurement_events is paged too; nothing was included, so
    # the rollup points at the next page.
    assert events["page"] == 1
    assert events["has_more"] is True
    assert events["next_page"] == 2
    versions = by_key[("contract_versions", None)]
    assert versions["dataset_id"] == 7
    assert versions["dataset_name"] == "orders"
    assert versions["included"] == 1
    assert versions["total"] == 3
    runs = by_key[("runs", None)]
    assert runs["included"] == 1
    assert runs["total"] == 4
    violations = by_key[("run_violations", 42)]
    assert violations["included"] == 2
    assert violations["total"] == 9
    assert violations["dataset_id"] == 7
    # run_violations is not a paged list: no page fields.
    assert violations["page"] is None
    assert violations["has_more"] is False
    assert violations["next_page"] is None
    # Complete lists never appear in the rollup.
    assert ("webhook_deliveries", None) not in by_key
    assert len(summary) == 5


def test_rollup_empty_when_nothing_truncated():
    summary = account_export_truncation._truncation_summary(
        [_dataset()], 1, [], 0, [], 0, [], 0, [], 0,
        lambda name: 1, lambda name: 0)
    assert summary == []


def test_pickle_by_leaf_path_and_old_path():
    leaf = account_export_truncation._truncation_summary
    blob = pickle.dumps(leaf)
    assert b"account_export_truncation" in blob
    assert pickle.loads(blob) is leaf
    old = pickle.loads(
        b"caccount_export_sections\n_truncation_summary\n.")
    assert old is leaf


CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def test_export_dataset_id_quirk_preserved(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    store.create_dataset(db, user_id, "orders", CONTRACT)
    second = store.create_dataset(db, user_id, "returns", CONTRACT)
    exported = store.export_account(db, user_id)
    # Preserved quirk, not fixed here: an unscoped export names
    # the last included dataset in export_dataset_id.
    assert exported["export_dataset_id"] == second
    assert exported["datasets_total"] == 2
    assert exported["truncation_summary"] == []
