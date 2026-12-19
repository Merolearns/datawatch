"""Sample dataset creation for first-run onboarding (track LW).

Extracted verbatim from onboarding.py: the labeled fictional demo
contract and rows, plus the idempotent create-or-reuse flow that
seeds the sample dataset and its first run. onboarding re-exports
every name here, so callers are unchanged. Patch
onboarding_sample (not onboarding) for moved behavior:
leaf-internal calls such as create_sample_dataset finding the
existing sample resolve in this module.
"""

import threading

import monitor
import store


SAMPLE_DATASET_NAME = "Sample bookkeeping file (demo)"

SAMPLE_FILENAME = "sample-bookkeeping-demo.csv"

SAMPLE_CONTRACT = {
    "name": SAMPLE_DATASET_NAME,
    "sample": True,
    "columns": [
        {
            "name": "transaction_id",
            "type": "string",
            "required": True,
            "unique": True,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "transaction_date",
            "type": "date",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "vendor",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "account_code",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": ["6100", "6200", "6300", "6400"],
        },
        {
            "name": "amount",
            "type": "number",
            "required": True,
            "unique": False,
            "min": 0,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "tax_amount",
            "type": "number",
            "required": True,
            "unique": False,
            "min": 0,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
        {
            "name": "status",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": ["posted", "pending", "reconciled"],
        },
        {
            "name": "receipt_email",
            "type": "email",
            "required": False,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": None,
            "allowed": None,
        },
    ],
}

# Fictional demo data only. The deliberate mistakes exercise required,
# type, range, allowed-value, and uniqueness checks in one short run.

SAMPLE_CSV = """transaction_id,transaction_date,vendor,account_code,amount,tax_amount,status,receipt_email
TXN-1001,2026-01-03,Sample Office Supply Co,6100,128.40,10.12,posted,receipts@example.com
TXN-1002,2026-01-04,Example Software LLC,6200,249.00,0.00,reconciled,billing@example.com
TXN-1003,2026-01-05,Demo Travel Services,6300,412.75,33.02,pending,travel@example.com
TXN-1004,2026-02-30,Sample Office Supply Co,6100,64.20,5.14,posted,receipts@example.com
TXN-1005,2026-01-07,,6200,89.99,7.20,posted,billing@example.com
TXN-1006,2026-01-08,Example Catering Co,9999,156.00,12.48,posted,events@example.com
TXN-1007,2026-01-09,Demo Travel Services,6300,-42.00,0.00,pending,travel@example.com
TXN-1008,2026-01-10,Example Software LLC,6200,199.00,15.92,paid,billing@example.com
TXN-1009,2026-01-11,Sample Office Supply Co,6100,73.25,5.86,posted,not-an-email
TXN-1001,2026-01-12,Example Catering Co,6400,210.50,16.84,reconciled,events@example.com
,2026-01-13,Demo Travel Services,6300,98.10,7.85,pending,travel@example.com
TXN-1012,2026-01-14,Example Software LLC,6200,"1,250.00",100.00,posted,billing@example.com
"""

_sample_lock = threading.Lock()

def is_sample_dataset(dataset):
    return bool(
        dataset
        and isinstance(dataset.get("contract"), dict)
        and dataset["contract"].get("sample") is True
    )

def find_sample_dataset(db_path, user_id):
    for summary in store.list_datasets(db_path, user_id):
        if summary.get("is_sample"):
            return store.get_dataset(db_path, summary["id"])
    return None

def _run_sample(db_path, dataset):
    store.set_alert_rules(db_path, dataset["id"], None, 0)
    return monitor.execute_run(
        db_path,
        dataset,
        SAMPLE_CSV,
        SAMPLE_FILENAME,
        source="sample",
        require_data_rows=True,
    )

def create_sample_dataset(db_path, user_id):
    """Create the labeled sample, its first run, and an alert rule.

    Returns (dataset_id, run_id, created, result). Repeating the action
    returns the existing sample instead of creating duplicates. The lock
    is process-local, matching the single-worker production shape.
    """
    with _sample_lock:
        existing = find_sample_dataset(db_path, user_id)
        if existing is not None:
            runs = store.list_runs(db_path, existing["id"], limit=1)
            if runs:
                return existing["id"], runs[0]["id"], False, None
            run_id, result = _run_sample(db_path, existing)
            return existing["id"], run_id, False, result

        # Check the run quota before creating anything, so a blocked
        # account does not get a half-finished sample dataset.
        store.check_run_quota(db_path, user_id)
        dataset_id = store.create_dataset(
            db_path, user_id, SAMPLE_DATASET_NAME, SAMPLE_CONTRACT
        )
        try:
            dataset = store.get_dataset(db_path, dataset_id)
            run_id, result = _run_sample(db_path, dataset)
        except Exception:  # noqa: BLE001 - deliberate: cleanup then re-raise
            store.delete_dataset(db_path, dataset_id, user_id)
            raise
        return dataset_id, run_id, True, result
