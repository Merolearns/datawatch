"""Track QZ: per-kind cross-rule validation in cross_validation_kinds.

Pins the leaf split: the kind branch chain of
_validate_cross_rules lives in cross_validation_kinds as
_validate_rule_kind, re-exported identically by
cross_validation, with the count-band checks still resolved
through cross_validation (the track OK dispatcher seam).
"""

import pickle
import subprocess
import sys

import pytest

import cross_core
import cross_validation
import cross_validation_helpers
import cross_validation_kinds as leaf


COLUMNS = [
    {"name": "start", "type": "date"},
    {"name": "end", "type": "date"},
    {"name": "qty", "type": "integer"},
    {"name": "price", "type": "number"},
    {"name": "total", "type": "number"},
    {"name": "status", "type": "string", "allowed": ["paid", "free"]},
    {"name": "note", "type": "string"},
    {"name": "region", "type": "string"},
]

TYPES = {column["name"]: column["type"] for column in COLUMNS}


def _kind(rule, columns=COLUMNS):
    names = cross_core.cross_rule_columns(rule)
    types = {
        column["name"]: column.get("type", "string") for column in columns
    }
    return leaf._validate_rule_kind(
        rule, rule["kind"], names, types, columns
    )


def _dispatch(rule, columns=COLUMNS):
    return cross_validation._validate_cross_rules(
        {"cross_rules": [rule]}, columns
    )


def test_reexport_identity():
    assert cross_validation._validate_rule_kind is leaf._validate_rule_kind
    assert leaf._validate_rule_kind.__module__ == "cross_validation_kinds"


def test_collaborator_identity():
    assert leaf.COMPARE_OPS is cross_core.COMPARE_OPS
    assert leaf.COMPARE_OPS is cross_validation.COMPARE_OPS
    assert leaf.MAX_TOLERANCE is cross_core.MAX_TOLERANCE
    assert leaf.MAX_ALLOWED_VALUE is cross_core.MAX_ALLOWED_VALUE
    assert leaf._validate_tolerance is \
        cross_validation_helpers._validate_tolerance
    assert leaf._validate_tolerance is cross_validation._validate_tolerance
    assert leaf._require_numeric is cross_validation._require_numeric
    assert leaf._validate_band is cross_validation._validate_band
    assert leaf._validate_aggregate_value is \
        cross_validation._validate_aggregate_value


def test_import_orders():
    for first in ("cross_validation_kinds", "cross_validation",
                  "cross_rules", "engine"):
        code = (
            f"import {first}; "
            "import cross_validation, cross_validation_kinds; "
            "assert cross_validation._validate_rule_kind is "
            "cross_validation_kinds._validate_rule_kind"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._validate_rule_kind)
    assert pickle.loads(blob) is leaf._validate_rule_kind


def test_pickle_old_path_resolves_through_reexport():
    blob = (
        b"c" + b"cross_validation\n_validate_rule_kind\n."
    )
    assert pickle.loads(blob) is leaf._validate_rule_kind


def test_date_order_round_trip():
    assert _kind({"kind": "date_order", "left": "start",
                  "right": "end"}) is None
    with pytest.raises(ValueError, match="two different columns"):
        _kind({"kind": "date_order", "left": "start", "right": "start"})
    with pytest.raises(ValueError, match="needs date columns"):
        _kind({"kind": "date_order", "left": "start", "right": "qty"})


def test_compare_round_trip():
    assert _kind({"kind": "compare", "left": "qty", "right": "total",
                  "op": "lte"}) is None
    with pytest.raises(ValueError, match="op must be lte, gte, or eq"):
        _kind({"kind": "compare", "left": "qty", "right": "total",
               "op": "lt"})
    with pytest.raises(ValueError, match="needs numeric columns"):
        _kind({"kind": "compare", "left": "qty", "right": "note",
               "op": "lte"})


def test_product_round_trip():
    assert _kind({"kind": "product", "left": "qty", "right": "price",
                  "result": "total"}) is None
    with pytest.raises(ValueError, match="must be a different column"):
        _kind({"kind": "product", "left": "qty", "right": "price",
               "result": "qty"})


def test_required_if_round_trip():
    assert _kind({"kind": "required_if", "when_column": "status",
                  "column": "note", "when_value": "paid"}) is None
    with pytest.raises(ValueError, match="could never fire"):
        _kind({"kind": "required_if", "when_column": "status",
               "column": "note", "when_value": "trial"})
    with pytest.raises(ValueError, match="needs two different columns"):
        _kind({"kind": "required_if", "when_column": "status",
               "column": "status", "when_value": "paid"})


def test_sum_equals_round_trip():
    assert _kind({"kind": "sum_equals", "column": "qty",
                  "expected": 10}) is None
    assert _kind({"kind": "sum_equals", "column": "qty",
                  "expected_column": "total"}) is None
    with pytest.raises(ValueError, match="exactly one expected total"):
        _kind({"kind": "sum_equals", "column": "qty", "expected": 10,
               "expected_column": "total"})
    with pytest.raises(ValueError, match="must be a different column"):
        _kind({"kind": "sum_equals", "column": "qty",
               "expected_column": "qty"})


def test_balance_and_total_band_round_trip():
    assert _kind({"kind": "balance", "left": "qty",
                  "right": "total"}) is None
    with pytest.raises(ValueError, match="two different columns"):
        _kind({"kind": "balance", "left": "qty", "right": "qty"})
    assert _kind({"kind": "total_band", "column": "qty",
                  "min": 0, "max": 100}) is None
    with pytest.raises(ValueError, match="minimum is above its maximum"):
        _kind({"kind": "total_band", "column": "qty",
               "min": 10, "max": 5})


def test_group_unique_round_trip():
    assert _kind({"kind": "group_unique", "column": "region",
                  "group_by": "status"}) is None
    with pytest.raises(ValueError, match="two different columns"):
        _kind({"kind": "group_unique", "column": "region",
               "group_by": "region"})


def test_group_sum_equals_round_trip():
    assert _kind({"kind": "group_sum_equals", "column": "qty",
                  "group_by": "region", "expected": 5}) is None
    with pytest.raises(ValueError, match="exactly one expected subtotal"):
        _kind({"kind": "group_sum_equals", "column": "qty",
               "group_by": "region"})
    with pytest.raises(ValueError, match="needs two different columns"):
        _kind({"kind": "group_sum_equals", "column": "qty",
               "group_by": "qty", "expected": 5})


def test_count_bands_through_dispatcher():
    assert _dispatch({"kind": "row_count_band", "min_rows": 1}) is None
    with pytest.raises(ValueError, match="Row count rule"):
        _dispatch({"kind": "row_count_band", "min_rows": -1})
    assert _dispatch({"kind": "group_count_band", "group_by": "region",
                      "min_rows": 1, "max_rows": 9}) is None
    with pytest.raises(ValueError, match="Group count rule"):
        _dispatch({"kind": "group_count_band", "group_by": "region",
                   "min_rows": -1})


def test_count_band_dispatcher_patch_seam(monkeypatch):
    calls = []
    monkeypatch.setattr(
        cross_validation, "_validate_row_count_band", calls.append
    )
    _dispatch({"kind": "row_count_band", "min_rows": 1})
    assert calls == [{"kind": "row_count_band", "min_rows": 1}]
    calls = []
    monkeypatch.setattr(
        cross_validation, "_validate_group_count_band", calls.append
    )
    _dispatch({"kind": "group_count_band", "group_by": "region",
               "min_rows": 1})
    assert calls == [{"kind": "group_count_band", "group_by": "region",
                      "min_rows": 1}]


def test_rule_kind_dispatcher_patch_seam(monkeypatch):
    seen = []
    monkeypatch.setattr(
        cross_validation, "_validate_rule_kind",
        lambda rule, kind, names, types, columns: seen.append(kind),
    )
    _dispatch({"kind": "group_unique", "column": "region",
               "group_by": "status"})
    assert seen == ["group_unique"]


def test_dispatch_full_contract_round_trip():
    contract = {"cross_rules": [
        {"kind": "date_order", "left": "start", "right": "end"},
        {"kind": "compare", "left": "qty", "right": "total", "op": "gte"},
        {"kind": "product", "left": "qty", "right": "price",
         "result": "total"},
        {"kind": "sum_equals", "column": "qty", "expected": 10},
    ]}
    assert cross_validation._validate_cross_rules(
        contract, COLUMNS) is None
    bad = {"cross_rules": [
        {"kind": "date_order", "left": "start", "right": "start"},
    ]}
    with pytest.raises(ValueError, match="two different columns"):
        cross_validation._validate_cross_rules(bad, COLUMNS)
