"""Track AE: per-group acknowledgement, near-ceiling indicator,
semantic no-op detection.

A grouped rule's warnings can be acknowledged for one named group
without covering other groups under the same rule. Whole-rule
acknowledgement stays available and overlaps are rejected. The
digest and dataset page flag acknowledgements whose latest
matched volume is within 20 percent of their ceiling, with the
numbers shown. Contract saves that differ only cosmetically
(allowed-list order, explicit-versus-omitted defaults) create no
version and reactivate nothing.
"""

import pytest

import digest
import engine
import monitor
import store
from app import create_app

CONTRACT = {
    "name": "sales",
    "columns": [
        {"name": "location", "type": "string", "required": True},
        {"name": "sku", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ],
    "cross_rules": [
        {
            "kind": "group_sum_equals",
            "column": "amount",
            "group_by": "location",
            "expected": 100,
            "severity": "warning",
        },
    ],
}

# north sums to 90 and east to 80 (both warn); south sums to 100.
CSV = (
    "location,sku,amount\n"
    "north,a,40\n"
    "north,b,50\n"
    "south,c,100\n"
    "east,d,80\n"
)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123"})
    return c


def owner_id(db):
    return store.get_user(db, "owner")["id"]


def make_dataset(db, contract=None):
    return store.create_dataset(
        db, owner_id(db), "sales", contract or CONTRACT
    )


def run_file(db, dataset_id, text=CSV, source="manual"):
    return monitor.execute_run(
        db, store.get_dataset(db, dataset_id), text, "sales.csv",
        source=source,
    )


def ack_group(db, dataset_id, group="north", **kwargs):
    kwargs.setdefault("column_name", "location")
    kwargs.setdefault("rule", "group_sum_equals")
    return store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), group=group, **kwargs
    )


# --- Per-group acknowledgement ---------------------------------------


def test_group_violations_carry_group_identity(db, client):
    dataset_id = make_dataset(db)
    _run_id, result = run_file(db, dataset_id)
    groups = {
        v["group"] for v in result["violations"]
        if v["rule"] == "group_sum_equals"
    }
    assert groups == {"north", "east"}
    assert all(
        v["group_by"] == "location" for v in result["violations"]
    )
    summary_groups = {
        g["group"] for g in result["violations_summary"]
        if g["rule"] == "group_sum_equals"
    }
    assert summary_groups == {"north", "east"}


def test_per_group_ack_covers_only_that_group(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = ack_group(db, dataset_id)
    assert error is None and ack_id
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 1
    assert result["summary"]["warnings"] == 1
    by_group = {
        v["group"]: bool(v.get("acknowledged"))
        for v in result["violations"]
    }
    assert by_group == {"north": True, "east": False}
    ack = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )[0]
    assert ack["group_value"] == "north"
    assert ack["column_name"] == "location"
    assert ack["observed_count"] == 1
    assert ack["ceiling"] == 11


def test_per_group_ack_observed_only(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    _id, error = ack_group(db, dataset_id, group="west")
    assert error and "not on the latest run" in error
    # south passed, so it produced no warning to acknowledge.
    _id, error = ack_group(db, dataset_id, group="south")
    assert error and "not on the latest run" in error


def test_per_group_ack_rejects_non_group_rule(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    _id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "amount", "range", group="north"
    )
    assert error and "Only grouped rules" in error


def test_per_group_ack_rejects_error_severity(db, client):
    contract = {
        **CONTRACT,
        "cross_rules": [
            {**CONTRACT["cross_rules"][0], "severity": "error"}
        ],
    }
    dataset_id = make_dataset(db, contract)
    run_file(db, dataset_id)
    _id, error = ack_group(db, dataset_id)
    assert error and "Only warnings" in error


def test_overlap_whole_rule_and_per_group_rejected(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = ack_group(db, dataset_id)
    assert error is None
    # Whole rule over the same rule overlaps the per-group ack.
    _id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "amount", "group_sum_equals"
    )
    assert error and "overlapping" in error
    # Same group again is a duplicate.
    _id, error = ack_group(db, dataset_id)
    assert error and "already acknowledged" in error
    # A different group is fine.
    other_id, error = ack_group(db, dataset_id, group="east")
    assert error is None and other_id != ack_id


def test_overlap_per_group_after_whole_rule_rejected(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    _id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "amount", "group_sum_equals"
    )
    assert error is None
    _id, error = ack_group(db, dataset_id)
    assert error and "overlapping" in error


def test_per_group_ceiling_counts_only_that_group(db, client):
    contract = {
        "name": "stock",
        "columns": [
            {"name": "location", "type": "string", "required": True},
            {"name": "sku", "type": "string", "required": True},
        ],
        "cross_rules": [
            {
                "kind": "group_unique",
                "column": "sku",
                "group_by": "location",
                "severity": "warning",
            }
        ],
    }
    dataset_id = make_dataset(db, contract)

    def repeats(location, count):
        return [f"{location},same"] * (count + 1)

    header = "location,sku\n"
    run_file(
        db, dataset_id,
        header + "\n".join(repeats("north", 2) + repeats("east", 2))
        + "\n",
    )
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "location", "group_unique",
        group="north",
    )
    assert error is None
    ack = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )[0]
    # Observed is north's two repeats only; ceiling 12.
    assert ack["observed_count"] == 2
    assert ack["ceiling"] == 12
    # North grows to 13 repeats: 12 covered, 1 excess; east's two
    # repeats stay ordinary warnings.
    _run_id, result = run_file(
        db, dataset_id,
        header + "\n".join(repeats("north", 13) + repeats("east", 2))
        + "\n",
    )
    assert result["acknowledged_warnings"] == 12
    assert result["acknowledgement_excess_warnings"] == 1
    assert result["summary"]["warnings"] == 3
    detail = result["acknowledgement_excess_detail"]
    assert len(detail) == 1
    assert detail[0]["group"] == "north"
    assert detail[0]["group_by"] == "location"
    assert detail[0]["matched"] == 13


def test_per_group_ack_scopes_and_revoke(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = ack_group(
        db, dataset_id, scope="next_delivery"
    )
    assert error is None
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 1
    # Consumed: the next delivery counts north again.
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 0
    assert result["summary"]["warnings"] == 2
    ack_id, error = ack_group(db, dataset_id)
    assert error is None
    assert store.revoke_warning_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 0


def test_dataset_page_offers_group_scope_and_labels(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "only location" in page
    assert "including groups that appear later" in page
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements",
        data={
            "column": "amount",
            "rule": "group_sum_equals",
            "group_scope": "group",
            "group": "north",
            "group_by": "location",
            "scope": "until_contract_change",
        },
    )
    assert resp.status_code == 302
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "group location" in page
    assert "only" in page
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 1
    assert result["summary"]["warnings"] == 1


def test_share_page_names_acknowledged_group(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = ack_group(db, dataset_id)
    assert error is None
    run_id, _result = run_file(db, dataset_id)
    import secrets
    from datetime import datetime, timedelta, timezone

    token = secrets.token_urlsafe(32)
    store.create_share_link(
        db, run_id, token,
        (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    )
    page = client.get(f"/share/{token}").get_data(as_text=True)
    assert "location &#39;north&#39;" in page or "location 'north'" in page


# --- Near-ceiling indicator ------------------------------------------


def test_near_ceiling_flag_and_digest(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = ack_group(db, dataset_id)
    assert error is None
    # Ceiling is 11; a quiet delivery matches 1, not near.
    run_file(db, dataset_id)
    ack = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )[0]
    assert ack["last_matched_count"] == 1
    assert ack["near_ceiling"] is False
    assert store.near_ceiling_acknowledgements(db, owner_id(db)) == {}

    # North now fails as nine separate group warnings is not
    # possible for group_sum (one per group), so drive matched
    # volume through a group_unique dataset instead below; here
    # raise matched by lowering the ceiling to the observed edge.
    conn_ack = ack
    assert conn_ack["ceiling"] == 11
    # Directly record a matched count at the 80 percent edge.
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET last_matched_count = 9 WHERE id = ?",
            (ack_id,),
        )
    ack = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )[0]
    assert ack["near_ceiling"] is True
    near = store.near_ceiling_acknowledgements(db, owner_id(db))
    assert [a["id"] for a in near[dataset_id]] == [ack_id]
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "near ceiling: 9 of 11" in page
    summary = digest.weekly_digest(db, owner_id(db))
    assert summary["totals"]["near_ceiling_acknowledgements"] == 1
    row = summary["datasets"][0]
    assert row["near_ceiling_acknowledgements"][0]["group_value"] == (
        "north"
    )
    page = client.get("/digest").get_data(as_text=True)
    assert "near its growth ceiling" in page
    assert "matched 9 of 11" in page


def test_near_ceiling_from_real_delivery(db, client):
    contract = {
        "name": "stock",
        "columns": [
            {"name": "location", "type": "string", "required": True},
            {"name": "sku", "type": "string", "required": True},
        ],
        "cross_rules": [
            {
                "kind": "group_unique",
                "column": "sku",
                "group_by": "location",
                "severity": "warning",
            }
        ],
    }
    dataset_id = make_dataset(db, contract)
    header = "location,sku\n"
    run_file(db, dataset_id, header + "north,same\n" * 2)
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), "location", "group_unique",
        group="north",
    )
    assert error is None
    # Observed 1, ceiling 11. Nine repeats match 9, past 80%.
    run_file(db, dataset_id, header + "north,same\n" * 10)
    ack = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )[0]
    assert ack["last_matched_count"] == 9
    assert ack["near_ceiling"] is True


# --- Semantic no-op detection ----------------------------------------


def test_semantic_equality_matrix():
    base = {
        "name": "orders",
        "columns": [
            {
                "name": "channel",
                "type": "string",
                "allowed": ["web", "store"],
            },
            {"name": "amount", "type": "number", "min": 0},
        ],
        "cross_rules": [
            {
                "kind": "compare",
                "left": "amount",
                "right": "amount",
                "op": "lte",
            }
        ],
    }
    cosmetic = {
        "name": "orders",
        "columns": [
            {
                "name": "channel",
                "allowed": ["store", "web", "web"],
                "required": False,
                "unique": False,
                "min": None,
                "max": None,
                "pattern": None,
                "aliases": [],
                "severity": "error",
                "severity_rules": {"allowed": "error"},
            },
            {"name": "amount", "type": "number", "min": "0.0"},
        ],
        "cross_rules": [
            {
                "kind": "compare",
                "left": "amount",
                "right": "amount",
                "op": "lte",
                "severity": "error",
                "tolerance": 0,
            }
        ],
    }
    assert engine.contracts_semantically_equal(base, cosmetic)
    assert engine.contracts_semantically_equal(
        {"columns": []}, {"columns": [], "cross_rules": []}
    )
    changed = {
        **base,
        "columns": [
            {**base["columns"][0], "allowed": ["web", "store", "app"]},
            base["columns"][1],
        ],
    }
    assert not engine.contracts_semantically_equal(base, changed)
    stricter = {
        **base,
        "columns": [
            base["columns"][0],
            {**base["columns"][1], "min": 1},
        ],
    }
    assert not engine.contracts_semantically_equal(base, stricter)
    warning = {
        **base,
        "columns": [
            {**base["columns"][0], "severity": "warning"},
            base["columns"][1],
        ],
    }
    assert not engine.contracts_semantically_equal(base, warning)


def test_semantic_noop_save_creates_no_version(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    ack_id, error = ack_group(db, dataset_id)
    assert error is None
    cosmetic = {
        "name": "sales",
        "columns": [
            {
                "name": "location",
                "type": "string",
                "required": True,
                "unique": False,
                "severity": "error",
                "allowed": None,
                "aliases": [],
            },
            {"name": "sku", "required": True},
            {"name": "amount", "type": "number", "required": True,
             "min": None},
        ],
        "cross_rules": [
            {
                "kind": "group_sum_equals",
                "column": "amount",
                "group_by": "location",
                "expected": "100.0",
                "severity": "warning",
                "tolerance": 0,
            }
        ],
    }
    # expected must be numeric in a saved contract; use 100.0.
    cosmetic["cross_rules"][0]["expected"] = 100.0
    version, changed = store.update_dataset_contract(
        db, dataset_id, owner_id(db), "sales", cosmetic,
        return_changed=True,
    )
    assert changed is False
    assert version == 1
    # Acknowledgement still applies: no reactivation.
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 1
    # A real change still versions and reactivates.
    real = {
        **CONTRACT,
        "cross_rules": [
            {**CONTRACT["cross_rules"][0], "expected": 90}
        ],
    }
    version, changed = store.update_dataset_contract(
        db, dataset_id, owner_id(db), "sales", real,
        return_changed=True,
    )
    assert changed is True and version == 2
    _run_id, result = run_file(db, dataset_id)
    assert result["acknowledged_warnings"] == 0


def test_ack_binds_to_rule_instance(db, client):
    contract = {
        "name": "sales",
        "columns": [
            {"name": "location", "type": "string", "required": True},
            {"name": "amount", "type": "number", "required": True},
            {"name": "refund", "type": "number", "required": True},
        ],
        "cross_rules": [
            {
                "kind": "group_sum_equals", "column": "amount",
                "group_by": "location", "expected": 100,
                "severity": "warning",
            },
            {
                "kind": "group_sum_equals", "column": "refund",
                "group_by": "location", "expected": 50,
                "severity": "warning",
            },
        ],
    }
    dataset_id = make_dataset(db, contract)
    text = "location,amount,refund\nnorth,90,40\n"
    run_file(db, dataset_id, text)
    # Without a fingerprint the exact rule is ambiguous.
    _id, error = ack_group(db, dataset_id)
    assert error and "More than one rule" in error
    _run_id, groups, _truncated = store.latest_warning_groups(
        db, dataset_id
    )
    amount_group = next(
        g for g in groups if g["column"] == "amount"
    )
    ack_id, error = ack_group(
        db, dataset_id,
        rule_fingerprint=amount_group["rule_fingerprint"],
    )
    assert error is None and ack_id
    _run_id, result = run_file(db, dataset_id, text)
    # Only the amount rule's north warning is acknowledged; the
    # refund rule's north warning still counts.
    assert result["acknowledged_warnings"] == 1
    assert result["summary"]["warnings"] == 1
    acked = [
        v for v in result["violations"] if v.get("acknowledged")
    ]
    assert [v["column"] for v in acked] == ["amount"]
