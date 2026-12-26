"""Contract export view body (track TF).

Extracted verbatim from contract_io_routes.py with no behavior
change: same payload shape, filename cleanup, and response
headers. contract_io_routes keeps a thin wrapper under the
original name because the registered view must keep its module
home on contract_io_routes; the wrapper delegates here. Patch
target for the export body is this module, contract_export_route;
patching contract_io_routes.dataset_contract_export replaces
only the wrapper. The column keys and export format are bound
from builder_routes, the identical objects contract_io_routes
binds.
"""

import json
import re

from flask import Response, abort, current_app, session

import builder_routes
import checker
import store

_CONTRACT_COLUMN_KEYS = builder_routes._CONTRACT_COLUMN_KEYS
_keep_contract_key = builder_routes._keep_contract_key
CONTRACT_EXPORT_FORMAT = builder_routes.CONTRACT_EXPORT_FORMAT


def dataset_contract_export(dataset_id):
    dataset = store.get_dataset(current_app.config["DB_PATH"], dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    contract = {
        "name": dataset["name"],
        "columns": [
            {
                key: column.get(key)
                for key in _CONTRACT_COLUMN_KEYS
                if _keep_contract_key(column, key)
            }
            for column in dataset["contract"].get("columns", [])
            if isinstance(column, dict)
        ],
    }
    lists = checker.sanitize_expected_lists(
        dataset["contract"].get("expected_lists")
    )
    if dataset["contract"].get("cross_rules"):
        contract["cross_rules"] = checker.sanitize_cross_rules(
            dataset["contract"]["cross_rules"],
            {column["name"] for column in contract["columns"]},
            set(lists),
        )
    if lists:
        contract["expected_lists"] = lists
    payload = {
        "format": CONTRACT_EXPORT_FORMAT,
        "version": 1,
        "name": dataset["name"],
        "contract": contract,
    }
    filename = re.sub(r"[^A-Za-z0-9._-]+", "-", dataset["name"]).strip("-")
    resp = Response(
        json.dumps(payload, indent=2) + "\n",
        mimetype="application/json",
    )
    resp.headers["Content-Disposition"] = (
        f'attachment; filename="{filename or "contract"}-contract.json"'
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp
