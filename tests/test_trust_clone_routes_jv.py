"""Track JV pins: clone route extracted from trust.py into
trust_clone_routes.py."""

import json
import re
import subprocess
import sys

import trust
import trust_clone_routes
from app import create_app


def test_register_identity():
    assert trust.register_clone_routes is trust_clone_routes.register


def test_leaf_import_without_trust():
    code = (
        "import sys; import trust_clone_routes; "
        "assert 'trust' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_clone_route_total_and_order(tmp_path):
    app = create_app(str(tmp_path / "jv.db"))
    rules = list(app.url_map.iter_rules())
    assert len(rules) == 110
    pairs = [(r.rule, r.endpoint) for r in rules]
    idx = pairs.index(
        ("/datasets/<int:dataset_id>/clone", "dataset_clone"))
    assert pairs[idx - 1][1] == "dataset_version_diff"
    assert pairs[idx + 1][1] == "dataset_delete"
    clone = rules[idx]
    assert clone.methods == {"POST", "OPTIONS"}
    with app.test_request_context():
        from flask import url_for
        assert url_for("dataset_clone", dataset_id=3) == \
            "/datasets/3/clone"
    assert app.test_client().get("/datasets/1/clone").status_code == 405


def test_clone_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(str(tmp_path / "jv2.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    refused = client.post("/datasets/1/clone", data={})
    assert refused.status_code in (302, 401, 403)
    client.post(
        "/register",
        data={"username": "jvtester", "password": "password123"},
        follow_redirects=True,
    )
    page = client.get("/").get_data(as_text=True)
    token = re.search(
        r'name="create_token" value="([^"]+)"', page).group(1)
    contract = {
        "name": "Weekly orders",
        "columns": [
            {"name": "order_id", "type": "integer",
             "required": True, "unique": True},
        ],
    }
    made = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(contract),
              "create_token": token},
    )
    assert made.status_code == 302
    source_id = made.location.rstrip("/").split("/")[-1]
    page = client.get(f"/datasets/{source_id}").get_data(as_text=True)
    token = re.search(
        r'name="create_token" value="([^"]+)"', page).group(1)
    cloned = client.post(
        f"/datasets/{source_id}/clone",
        data={"new_name": "Client B orders",
              "create_token": token},
    )
    assert cloned.status_code == 302
    assert cloned.location.rstrip("/").split("/")[-1] != source_id
