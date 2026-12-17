import csv
import datetime
import functools
import hashlib
import io
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
from collections import deque

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect, generate_csrf

import auth
import charts
import checker
import digest
import edge
import dbconn
import engine
import jobqueue
import events
import health
import mailer
import monitor
import onboarding
import pilot
import print_identity
import recurring
import store
import suggestions
import trust


def _col(name, col_type, required=False, unique=False, min=None, max=None,
         pattern=None, allowed=None):
    return {
        "name": name,
        "type": col_type,
        "required": required,
        "unique": unique,
        "min": min,
        "max": max,
        "pattern": pattern,
        "allowed": allowed,
    }


ORDERS_CONTRACT = {
    "name": "orders",
    "columns": [
        _col("order_id", "integer", required=True, unique=True),
        _col("customer_email", "email", required=True),
        _col("amount", "number", required=True, min=0),
        _col("status", "string", required=True,
             allowed=["pending", "paid", "shipped", "refunded"]),
        _col("created_at", "date", required=True),
    ],
}


def _to_limit(raw, col_type):
    """Parse a min/max form value: float for numeric columns, ISO string for
    dates, None when blank. Returns (value, error-or-None)."""
    if len(raw or "") > engine.MAX_LIMIT:
        return None, f"Min/max can have up to {engine.MAX_LIMIT} characters."
    raw = (raw or "").strip()
    if not raw:
        return None, None
    if col_type in ("integer", "number"):
        try:
            number = float(raw)
            if not math.isfinite(number):
                return None, "Min/max must be a finite number."
            return number, None
        except ValueError:
            return None, f"Min/max must be a number, got {raw!r}."
    return raw, None


def _parse_contract_form(form):
    """Build a contract dict from the builder form.

    Returns (contract, error): error is a plain string when the form is
    invalid (duplicate column, bad number, bad regex), else None.
    """
    names = form.getlist("col_name")
    types = form.getlist("col_type")
    requireds = form.getlist("col_required")
    uniques = form.getlist("col_unique")
    mins = form.getlist("col_min")
    maxs = form.getlist("col_max")
    patterns = form.getlist("col_pattern")
    alloweds = form.getlist("col_allowed")
    aliases_list = form.getlist("col_aliases")
    date_formats = form.getlist("col_date_format")
    severities = form.getlist("col_severity")
    rule_severities = {
        kind: form.getlist(f"col_severity_{kind}")
        for kind in engine.SEVERITY_RULES
    }

    if len(names) > engine.MAX_COLUMNS:
        return None, f"A contract can have up to {engine.MAX_COLUMNS} columns."
    columns = []
    seen_names = set()
    for i in range(len(names)):
        name = names[i].strip()
        if not name:
            continue
        if len(name) > engine.MAX_COLUMN_NAME:
            return None, f"Column names can have up to {engine.MAX_COLUMN_NAME} characters."
        if name in seen_names:
            return None, f"Column {name!r} is listed twice."
        seen_names.add(name)

        col_type = types[i].strip() if i < len(types) else "string"
        min_raw = mins[i] if i < len(mins) else ""
        max_raw = maxs[i] if i < len(maxs) else ""
        minv, err = _to_limit(min_raw, col_type)
        if err:
            return None, f"{name}: {err}"
        maxv, err = _to_limit(max_raw, col_type)
        if err:
            return None, f"{name}: {err}"
        pattern = (
            patterns[i].strip() if i < len(patterns) and patterns[i].strip() else None
        )
        col = {
            "name": name,
            "type": col_type,
            "required": (requireds[i] == "yes") if i < len(requireds) else False,
            "unique": (uniques[i] == "yes") if i < len(uniques) else False,
            "min": minv,
            "max": maxv,
            "pattern": pattern,
            "allowed": None,
            "aliases": None,
        }
        if (
            i < len(date_formats)
            and col_type == "date"
            and date_formats[i].strip() in engine.DATE_FORMATS
        ):
            col["date_format"] = date_formats[i].strip()
        # Severity is stored only when it is not the error default, so
        # existing contracts keep their exact shape.
        if i < len(severities) and severities[i].strip() == "warning":
            col["severity"] = "warning"
        # Per-rule overrides: blank means follow the column severity.
        # The map is stored only when at least one override is set.
        overrides = {}
        for kind in engine.SEVERITY_RULES:
            values = rule_severities[kind]
            value = values[i].strip() if i < len(values) else ""
            if not value:
                continue
            if value not in engine.SEVERITIES:
                return None, (
                    f"{name}: {kind} severity must be error, warning, "
                    "or blank for the column severity."
                )
            if value != col.get("severity", "error"):
                overrides[kind] = value
        if overrides:
            col["severity_rules"] = overrides

        if i < len(aliases_list):
            raw_aliases = aliases_list[i]
            if len(raw_aliases) > engine.MAX_ALIASES * (
                engine.MAX_COLUMN_NAME + 1
            ):
                return None, f"Header aliases for {name!r} exceed the text limit."
            aliases = []
            for alias in raw_aliases.split(","):
                alias = alias.strip()
                if alias and alias not in aliases:
                    aliases.append(alias)
            if aliases:
                col["aliases"] = aliases

        if i < len(alloweds):
            raw_allowed = alloweds[i]
            if len(raw_allowed) > engine.MAX_ALLOWED * (engine.MAX_ALLOWED_VALUE + 1):
                return None, f"Allowed values for {name!r} exceed the text limit."
            allowed = [x.strip() for x in raw_allowed.split(",") if x.strip()]
            if allowed:
                col["allowed"] = allowed

        columns.append(col)

    contract = {
        "name": form.get("dataset_name", "").strip() or "Untitled dataset",
        "columns": columns,
    }
    rules, error = _parse_cross_rules_form(form)
    if error:
        return None, error
    if rules:
        contract["cross_rules"] = rules
    lists, error = _parse_expected_lists_form(form)
    if error:
        return None, error
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=contract["name"], check_patterns=True)
    except ValueError as exc:
        return None, str(exc)
    return contract, None



def _parse_expected_lists_form(form):
    """Named expected lists from the builder. Returns (lists, error).

    One row per list: a name plus values one per line. Blank rows
    are the spare row and are skipped; a name without values or
    values without a name is unfinished, never dropped quietly.
    Shape caps are judged by engine.validate_contract.
    """
    names = form.getlist("list_name")
    values_list = form.getlist("list_values")
    if len(names) > engine.MAX_EXPECTED_LISTS + 1:
        return None, (
            f"A contract can have up to {engine.MAX_EXPECTED_LISTS} "
            "named expected lists."
        )
    lists = {}
    for i, raw_name in enumerate(names):
        name = raw_name.strip()
        raw_values = values_list[i] if i < len(values_list) else ""
        values = [
            value.strip()
            for value in raw_values.splitlines()
            if value.strip()
        ]
        if not name and not values:
            continue
        if not name:
            return None, (
                "One expected list has values but no name. Name "
                "it so rules can reference it, or clear its values."
            )
        if not values:
            return None, (
                f"Expected list {name!r} has no groups. Add one "
                "group per line, or clear its name."
            )
        if name in lists:
            return None, f"Expected list {name!r} is defined twice."
        lists[name] = values
    return lists, None


def _list_rows(lists):
    """Normalize contract expected lists to builder row shape.

    Accepts the contract dict or already-built builder rows (a
    rejected form's prefill), so callers never double-convert.
    """
    if isinstance(lists, list):
        return lists
    rows = []
    if isinstance(lists, dict):
        for name, values in lists.items():
            rows.append(
                {
                    "name": name,
                    "groups": "\n".join(values or []),
                }
            )
    return rows


def _builder_list_prefill(form):
    """Rebuild expected-list rows from a rejected form."""
    names = form.getlist("list_name")[:engine.MAX_EXPECTED_LISTS + 1]
    values_list = form.getlist("list_values")
    rows = []
    for i, name in enumerate(names):
        rows.append(
            {
                "name": name[:engine.MAX_EXPECTED_LIST_NAME],
                "groups": (
                    values_list[i][
                        : engine.MAX_EXPECTED_GROUPS
                        * (engine.MAX_ALLOWED_VALUE + 2)
                    ]
                    if i < len(values_list)
                    else ""
                ),
            }
        )
    return rows

def _parse_cross_rules_form(form):
    """Cross-field rules from the builder form. Returns (rules, error).

    One form row per rule; blank-kind rows are the spare row and are
    skipped. Column references and type fit are judged by
    engine.validate_contract with the rest of the contract, so a rule
    pointing at a renamed column fails with a plain message.
    """
    kinds = form.getlist("rule_kind")
    if len(kinds) > engine.MAX_CROSS_RULES + 1:
        return None, (
            f"A contract can have up to {engine.MAX_CROSS_RULES} "
            "cross-field rules."
        )
    lefts = form.getlist("rule_left")
    ops = form.getlist("rule_op")
    rights = form.getlist("rule_right")
    results = form.getlist("rule_result")
    tolerances = form.getlist("rule_tolerance")
    relatives = form.getlist("rule_relative_tolerance")
    when_values = form.getlist("rule_when_value")
    expecteds = form.getlist("rule_expected")
    minimums = form.getlist("rule_min")
    maximums = form.getlist("rule_max")
    rule_severities = form.getlist("rule_severity")
    filter_columns = form.getlist("rule_filter_column")
    filter_values = form.getlist("rule_filter_values")
    expected_groups = form.getlist("rule_expected_groups")
    expected_lists = form.getlist("rule_expected_list")
    strict_groups = form.getlist("rule_strict_groups")

    def field(values, i):
        return values[i].strip() if i < len(values) else ""

    def lines(values, i):
        # One value per line, so values containing commas work.
        if i >= len(values):
            return []
        return [
            value.strip()
            for value in values[i].splitlines()
            if value.strip()
        ]

    def tolerance(values, i, label):
        raw = field(values, i)
        if not raw:
            return None, None
        try:
            number = float(raw)
        except ValueError:
            return None, f"Cross-field rule {label} must be a number."
        if not math.isfinite(number):
            return None, f"Cross-field rule {label} must be a finite number."
        return number, None

    rules = []
    for i, raw_kind in enumerate(kinds):
        kind = raw_kind.strip()
        if not kind:
            # The spare row has column pickers prefilled, so typed
            # fields are the signal a rule was started and abandoned.
            # Never drop it quietly: the owner would believe a rule
            # exists that does not.
            if (
                field(tolerances, i)
                or field(relatives, i)
                or field(when_values, i)
                or field(expecteds, i)
                or field(minimums, i)
                or field(maximums, i)
                or field(filter_values, i)
                or field(expected_groups, i)
                or field(expected_lists, i)
                or field(strict_groups, i) == "yes"
                or field(rule_severities, i) == "warning"
            ):
                return None, (
                    "One cross-field rule row is unfinished: pick its "
                    "kind, or clear its numbers and trigger value."
                )
            continue
        # sum_equals_column and group_sum_equals_column are the
        # builder's spellings of sum rules whose expected total or
        # subtotal lives in another column.
        if kind not in engine.CROSS_RULE_KINDS and kind not in (
            "sum_equals_column", "group_sum_equals_column",
        ):
            return None, "Pick a cross-field rule kind from the list."
        left = field(lefts, i)
        right = field(rights, i)
        if kind == "date_order":
            rule = {"kind": kind, "left": left, "right": right}
        elif kind == "compare":
            rule = {
                "kind": kind,
                "left": left,
                "op": field(ops, i),
                "right": right,
            }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
        elif kind == "product":
            rule = {
                "kind": kind,
                "left": left,
                "right": right,
                "result": field(results, i),
            }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
            value, error = tolerance(
                relatives, i, "relative tolerance"
            )
            if error:
                return None, error
            if value is not None:
                rule["relative_tolerance"] = value
        elif kind == "required_if":
            rule = {
                "kind": kind,
                "when_column": left,
                "when_value": field(when_values, i),
                "column": right,
            }
        elif kind in ("sum_equals", "sum_equals_column", "balance"):
            if kind == "balance":
                rule = {"kind": kind, "left": left, "right": right}
            elif kind == "sum_equals_column":
                rule = {
                    "kind": "sum_equals",
                    "column": left,
                    "expected_column": right,
                }
            else:
                value, error = tolerance(expecteds, i, "expected total")
                if error:
                    return None, error
                if value is None:
                    return None, (
                        "A sum rule needs its expected total; type it, "
                        "or pick the sum-equals-total-column kind."
                    )
                rule = {
                    "kind": "sum_equals",
                    "column": left,
                    "expected": value,
                }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
        elif kind == "total_band":
            rule = {"kind": kind, "column": left}
            for values, key, label in (
                (minimums, "min", "minimum"),
                (maximums, "max", "maximum"),
            ):
                value, error = tolerance(values, i, label)
                if error:
                    return None, error
                if value is not None:
                    rule[key] = value
        elif kind == "row_count_band":
            rule = {"kind": kind}
            for values, key, label in (
                (minimums, "min_rows", "minimum rows"),
                (maximums, "max_rows", "maximum rows"),
            ):
                raw = field(values, i)
                if not raw:
                    continue
                try:
                    rule[key] = int(raw)
                except ValueError:
                    return None, (
                        f"Cross-field rule {label} must be a whole "
                        "number."
                    )
        elif kind == "group_unique":
            rule = {"kind": kind, "column": left, "group_by": right}
        elif kind in ("group_sum_equals", "group_sum_equals_column"):
            if kind == "group_sum_equals_column":
                rule = {
                    "kind": "group_sum_equals",
                    "column": left,
                    "group_by": right,
                    "expected_column": field(results, i),
                }
            else:
                value, error = tolerance(expecteds, i, "expected subtotal")
                if error:
                    return None, error
                if value is None:
                    return None, (
                        "A group sum rule needs the subtotal every "
                        "group must reach; type it, or pick the "
                        "group-sum-to-subtotal-column kind."
                    )
                rule = {
                    "kind": "group_sum_equals",
                    "column": left,
                    "group_by": right,
                    "expected": value,
                }
            value, error = tolerance(tolerances, i, "tolerance")
            if error:
                return None, error
            if value is not None:
                rule["tolerance"] = value
        else:  # group_count_band
            rule = {"kind": kind, "group_by": left}
            for values, key, label in (
                (minimums, "min_rows", "minimum rows per group"),
                (maximums, "max_rows", "maximum rows per group"),
            ):
                raw = field(values, i)
                if not raw:
                    continue
                try:
                    rule[key] = int(raw)
                except ValueError:
                    return None, (
                        f"Cross-field rule {label} must be a whole "
                        "number."
                    )
        # Optional row filter on aggregate and grouped rules:
        # count only rows whose filter column matches one of the
        # typed values, one per line so commas in values work.
        filter_column = field(filter_columns, i)
        values = lines(filter_values, i)
        if filter_column or values:
            if rule["kind"] not in engine.FILTERABLE_KINDS:
                return None, (
                    "Only sum, balance, total band, and grouped "
                    "rules can count filtered rows; clear the "
                    "filter fields on this rule."
                )
            if not filter_column or not values:
                return None, (
                    "A filtered rule needs both a filter column "
                    "and the values that count, or neither."
                )
            rule["filter_column"] = filter_column
            rule["filter_values"] = values
        # Optional expected groups on grouped rules: groups that
        # must arrive every delivery, one per line; strict mode
        # also flags arrived groups outside the list.
        groups = lines(expected_groups, i)
        list_name = field(expected_lists, i)
        strict = field(strict_groups, i)
        if groups or list_name or strict:
            if rule["kind"] not in engine.GROUP_KINDS:
                return None, (
                    "Only grouped rules can expect named groups; "
                    "clear the expected groups on this rule."
                )
            if strict not in ("", "yes"):
                return None, "Strict groups is on or off."
            if groups and list_name:
                return None, (
                    "A grouped rule takes its expected groups from "
                    "one place: the typed list or a named list, "
                    "not both. Clear one of them."
                )
            if strict == "yes" and not groups and not list_name:
                return None, (
                    "Strict groups needs the expected group list "
                    "it compares against, one group per line, or "
                    "a named list."
                )
            if groups:
                rule["expected_groups"] = groups
            if list_name:
                rule["expected_list"] = list_name
            if strict == "yes":
                rule["strict_groups"] = True
        severity = field(rule_severities, i)
        if severity == "warning":
            rule["severity"] = "warning"
        elif severity not in ("", "error"):
            return None, (
                "Cross-field rule severity must be error or warning."
            )
        rules.append(rule)
    return rules, None


def _rule_rows(rules):
    """Normalize contract cross-field rules to builder row shape."""
    rows = []
    for rule in rules or []:
        if not isinstance(rule, dict):
            continue
        kind = rule.get("kind") or ""
        if kind == "sum_equals" and rule.get("expected_column"):
            kind = "sum_equals_column"
        if kind == "group_sum_equals" and rule.get("expected_column"):
            kind = "group_sum_equals_column"
        rows.append(
            {
                "kind": kind,
                "left": (
                    rule.get("left")
                    or rule.get("when_column")
                    or rule.get("column")
                    or rule.get("group_by")
                    or ""
                ),
                "op": rule.get("op") or "lte",
                "right": (
                    rule.get("right")
                    or rule.get("group_by")
                    or (
                        rule.get("expected_column")
                        if kind == "sum_equals_column"
                        else None
                    )
                    or rule.get("column")
                    or ""
                ),
                "result": (
                    rule.get("result")
                    or (
                        rule.get("expected_column")
                        if kind == "group_sum_equals_column"
                        else None
                    )
                    or ""
                ),
                "tolerance": (
                    rule["tolerance"]
                    if rule.get("tolerance") is not None
                    else ""
                ),
                "relative_tolerance": (
                    rule["relative_tolerance"]
                    if rule.get("relative_tolerance") is not None
                    else ""
                ),
                "when_value": rule.get("when_value") or "",
                "expected": (
                    rule["expected"]
                    if rule.get("expected") is not None
                    else ""
                ),
                "min": (
                    rule["min"]
                    if rule.get("min") is not None
                    else rule.get("min_rows", "")
                ),
                "max": (
                    rule["max"]
                    if rule.get("max") is not None
                    else rule.get("max_rows", "")
                ),
                "severity": (
                    "warning" if rule.get("severity") == "warning"
                    else "error"
                ),
                "filter_column": rule.get("filter_column") or "",
                "filter_values": "\n".join(
                    rule.get("filter_values") or []
                ),
                "expected_groups": "\n".join(
                    rule.get("expected_groups") or []
                ),
                "expected_list": rule.get("expected_list") or "",
                "strict_groups": (
                    "yes" if rule.get("strict_groups") else ""
                ),
            }
        )
    return rows


def _builder_rule_prefill(form):
    """Rebuild cross-field rule rows from a rejected form."""
    kinds = form.getlist("rule_kind")[:engine.MAX_CROSS_RULES + 1]
    lefts = form.getlist("rule_left")
    ops = form.getlist("rule_op")
    rights = form.getlist("rule_right")
    results = form.getlist("rule_result")
    tolerances = form.getlist("rule_tolerance")
    relatives = form.getlist("rule_relative_tolerance")
    when_values = form.getlist("rule_when_value")
    expecteds = form.getlist("rule_expected")
    minimums = form.getlist("rule_min")
    maximums = form.getlist("rule_max")
    rule_severities = form.getlist("rule_severity")
    filter_columns = form.getlist("rule_filter_column")
    filter_values = form.getlist("rule_filter_values")
    expected_groups = form.getlist("rule_expected_groups")
    expected_lists = form.getlist("rule_expected_list")
    strict_groups = form.getlist("rule_strict_groups")

    def field(values, i, limit=engine.MAX_COLUMN_NAME):
        return values[i][:limit] if i < len(values) else ""

    rows = []
    for i, kind in enumerate(kinds):
        if kind not in engine.CROSS_RULE_KINDS and kind not in (
            "sum_equals_column", "group_sum_equals_column",
        ):
            continue
        rows.append(
            {
                "kind": kind,
                "left": field(lefts, i),
                "op": ops[i] if i < len(ops) and ops[i] in engine.COMPARE_OPS else "lte",
                "right": field(rights, i),
                "result": field(results, i),
                "tolerance": field(tolerances, i, engine.MAX_LIMIT),
                "relative_tolerance": field(relatives, i, engine.MAX_LIMIT),
                "when_value": field(when_values, i, engine.MAX_ALLOWED_VALUE),
                "expected": field(expecteds, i, engine.MAX_LIMIT),
                "min": field(minimums, i, engine.MAX_LIMIT),
                "max": field(maximums, i, engine.MAX_LIMIT),
                "severity": (
                    "warning"
                    if i < len(rule_severities)
                    and rule_severities[i].strip() == "warning"
                    else "error"
                ),
                "filter_column": field(filter_columns, i),
                "filter_values": field(
                    filter_values,
                    i,
                    engine.MAX_FILTER_VALUES
                    * (engine.MAX_ALLOWED_VALUE + 2),
                ),
                "expected_groups": field(
                    expected_groups,
                    i,
                    engine.MAX_EXPECTED_GROUPS
                    * (engine.MAX_ALLOWED_VALUE + 2),
                ),
                "expected_list": field(
                    expected_lists, i, engine.MAX_EXPECTED_LIST_NAME
                ),
                "strict_groups": (
                    "yes"
                    if i < len(strict_groups)
                    and strict_groups[i].strip() == "yes"
                    else ""
                ),
            }
        )
    return rows



CONTRACT_EXPORT_FORMAT = "datawatch-contract"
CONTRACT_IMPORT_MAX_BYTES = 1024 * 1024
_CONTRACT_COLUMN_KEYS = (
    "name", "type", "required", "unique", "min", "max", "pattern", "allowed",
    "aliases", "date_format", "severity", "severity_rules",
)


def _keep_contract_key(column, key):
    """Export/import shape: omit unset date_format, default severity,
    and empty per-rule overrides so older contracts stay identical."""
    if key == "date_format":
        return column.get(key) is not None
    if key == "severity":
        return column.get(key) == "warning"
    if key == "severity_rules":
        return bool(column.get(key))
    return True


def _sanitize_contract_name(raw):
    """Dataset name from an import: plain text, no controls, bounded."""
    if not isinstance(raw, str):
        return None
    name = "".join(
        ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127
    ).strip()
    return name[:engine.MAX_NAME] or None


def _parse_contract_import(text):
    """Parse an exported contract JSON into a validated contract.

    Accepts the export envelope or a bare contract object. Embedded
    IDs and unknown keys are dropped, the sample marker never carries
    over, and the result goes through the same validation as builder
    entry, pattern safety included. Returns (contract, error).
    """
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None, "That is not valid JSON."
    if not isinstance(payload, dict):
        return None, "Contract JSON must be an object."
    contract_in = payload.get("contract", payload)
    if not isinstance(contract_in, dict):
        return None, "Contract JSON must contain a contract object."
    columns_in = contract_in.get("columns")
    if not isinstance(columns_in, list) or not columns_in:
        return None, "A contract needs at least one column."
    columns = []
    for column in columns_in:
        if not isinstance(column, dict):
            return None, "Invalid contract column."
        cleaned = {
            key: column.get(key)
            for key in _CONTRACT_COLUMN_KEYS
            if _keep_contract_key(column, key)
        }
        for flag in ("required", "unique"):
            if cleaned[flag] is None:
                cleaned[flag] = False
        if cleaned["type"] is None:
            cleaned["type"] = "string"
        columns.append(cleaned)
    name = _sanitize_contract_name(
        payload.get("name") or contract_in.get("name")
    ) or "Imported contract"
    contract = {"name": name, "columns": columns}
    raw_rules = contract_in.get("cross_rules")
    if isinstance(raw_rules, list) and any(
        isinstance(rule, dict)
        and checker.cross_rule_keys(rule.get("kind")) is not None
        and not set(rule) <= set(checker.cross_rule_keys(rule.get("kind")))
        for rule in raw_rules
    ):
        # An unknown field inside a known rule could be a newer
        # rule option; dropping it would silently change the
        # rule's meaning, so the import refuses instead.
        return None, (
            "Some cross-field rules could not be imported: a rule "
            "carries fields this version does not understand."
        )
    raw_lists = contract_in.get("expected_lists")
    lists = checker.sanitize_expected_lists(raw_lists)
    if raw_lists is not None and lists != raw_lists:
        # A list that does not survive sanitizing whole would
        # silently change what referencing rules expect.
        return None, (
            "Some expected group lists could not be imported: "
            "check list names and values against the limits."
        )
    rules = checker.sanitize_cross_rules(
        raw_rules,
        {column["name"] for column in columns},
        set(lists),
    )
    if raw_rules is not None and (
        not isinstance(raw_rules, list) or len(rules) != len(raw_rules)
    ):
        return None, (
            "Some cross-field rules could not be imported: check the "
            f"rule kinds, columns, and the {engine.MAX_CROSS_RULES}-rule "
            "limit."
        )
    if rules:
        contract["cross_rules"] = rules
    if lists:
        contract["expected_lists"] = lists
    try:
        engine.validate_contract(contract, name=name, check_patterns=True)
    except ValueError as exc:
        return None, str(exc)
    return contract, None


def _builder_prefill(form):
    """Rebuild builder rows from a rejected form so edits are not lost."""
    names = form.getlist("col_name")[:engine.MAX_COLUMNS]
    types = form.getlist("col_type")
    requireds = form.getlist("col_required")
    uniques = form.getlist("col_unique")
    mins = form.getlist("col_min")
    maxs = form.getlist("col_max")
    patterns = form.getlist("col_pattern")
    alloweds = form.getlist("col_allowed")
    aliases_list = form.getlist("col_aliases")
    date_formats = form.getlist("col_date_format")
    severities = form.getlist("col_severity")
    rule_severities = {
        kind: form.getlist(f"col_severity_{kind}")
        for kind in engine.SEVERITY_RULES
    }
    columns = []
    for i, name in enumerate(names):
        col_type = types[i].strip() if i < len(types) else "string"
        if col_type not in engine.TYPES:
            col_type = "string"
        allowed = []
        if i < len(alloweds):
            allowed = [
                value.strip()
                for value in alloweds[i][:engine.MAX_ALLOWED_TEXT].split(",")
                if value.strip()
            ][:engine.MAX_ALLOWED]
        columns.append(
            {
                "name": name[:engine.MAX_COLUMN_NAME],
                "type": col_type,
                "required": i < len(requireds) and requireds[i] == "yes",
                "unique": i < len(uniques) and uniques[i] == "yes",
                "min": mins[i][:engine.MAX_LIMIT] if i < len(mins) else "",
                "max": maxs[i][:engine.MAX_LIMIT] if i < len(maxs) else "",
                "pattern": patterns[i][:500] if i < len(patterns) else "",
                "allowed": allowed or None,
                "aliases": (
                    [
                        alias.strip()
                        for alias in aliases_list[i][
                            : engine.MAX_ALIASES * (engine.MAX_COLUMN_NAME + 1)
                        ].split(",")
                        if alias.strip()
                    ][: engine.MAX_ALIASES]
                    if i < len(aliases_list)
                    else []
                )
                or None,
                "date_format": (
                    date_formats[i].strip()
                    if i < len(date_formats)
                    and date_formats[i].strip() in engine.DATE_FORMATS
                    else None
                ),
                "severity": (
                    "warning"
                    if i < len(severities) and severities[i].strip() == "warning"
                    else "error"
                ),
                "severity_rules": {
                    kind: values[i].strip()
                    for kind, values in rule_severities.items()
                    if i < len(values)
                    and values[i].strip() in engine.SEVERITIES
                },
            }
        )
    return columns or [
        {
            "name": "",
            "type": "string",
            "required": False,
            "unique": False,
            "min": "",
            "max": "",
            "pattern": "",
            "allowed": None,
            "aliases": None,
            "date_format": None,
            "severity": "error",
            "severity_rules": {},
        }
    ]


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "login required"}), 401
            # Preserve the return path so an expired session lands
            # back where the owner was (the builder draft itself is
            # kept in the browser; see static/builder-draft.js).
            if request.method == "GET":
                return redirect(
                    url_for("login", next=request.full_path.rstrip("?")))
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


class LoginRateLimiter:
    # In-memory and keyed by design: state resets on restart and
    # is per-process, which is sound only because the Dockerfile runs a
    # single gunicorn worker. Tracked keys are capped so a flood of
    # distinct keys cannot grow the map without bound. One instance
    # keys on (username, client IP) pairs, another on client IPs.
    def __init__(self, max_tracked=10000, limit=5):
        self._failures = {}
        self._lock = threading.Lock()
        self._max_tracked = max_tracked
        self._limit = limit

    def _prune(self, username, now):
        failures = self._failures.get(username)
        if failures is not None:
            while failures and failures[0] <= now - 900:
                failures.popleft()
            if not failures:
                del self._failures[username]
        return failures

    def is_locked(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            return failures is not None and len(failures) >= self._limit

    def record_failure(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            if failures:
                # Already locked: extra failures must not extend the lock
                # or grow the deque.
                if len(failures) < self._limit:
                    failures.append(now)
                return
            while len(self._failures) >= self._max_tracked:
                # Evict the oldest-inserted entry to stay bounded.
                del self._failures[next(iter(self._failures))]
            self._failures[username] = deque([now])

    def reset(self, username):
        with self._lock:
            self._failures.pop(username, None)


def _measurement_hooks(app):
    """Observe rendered checker results without changing the checker or its parsers."""
    from flask import template_rendered
    from markupsafe import escape
    from urllib.parse import urlsplit

    def safe_emit(event_type, properties, **ids):
        try:
            ids.setdefault("user_id", session.get("user_id"))
            with events.connect(app.config["DB_PATH"]) as conn:
                events.record(conn, event_type, properties, **ids)
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)

    def prepare_measurement_context():
        ctx = {}
        g.measurement_token = events.context.set(ctx)
        public = request.endpoint in (
            "dashboard",
            "checker.check",
            "checker.template_page",
            "checker.examples_index",
            "checker.example_page",
            "checker.save",
            "register",
            "login",
            "recurring.share_page",
            "measurement_download",
        )
        if request.endpoint == "dashboard" and session.get("user_id"):
            public = False
        if (
            request.endpoint == "checker.template_page"
            and (request.view_args or {}).get("slug") not in checker.TEMPLATES
        ):
            public = False
        if (
            request.endpoint == "checker.example_page"
            and (request.view_args or {}).get("slug") not in checker.EXAMPLES
        ):
            public = False
        if public:
            session.setdefault("measurement_anon", secrets.token_urlsafe(32))
        ctx["anon_id_hash"] = events.anon_hash(session.get("measurement_anon"))
        ctx["viewer_user_id"] = session.get("user_id")
        if session.get("user_id"):
            user = store.get_user_by_id(app.config["DB_PATH"], session["user_id"])
            ctx["source"] = user["measurement_source"] if user else "organic"
        if request.endpoint == "dataset_new":
            if (
                request.method == "POST"
                and request.form.get("contract_origin") == "template"
                and request.form.get("template_slug") in checker.TEMPLATES
            ):
                ctx["origin"] = "template"
                ctx["template_slug"] = request.form.get("template_slug")
                variant = request.form.get("template_variant")
                ctx["template_variant"] = (
                    variant if variant in checker.TEMPLATE_VARIANTS else None
                )
            elif (
                request.method == "POST"
                and request.form.get("contract_origin") == "example"
                and request.form.get("example_slug") in checker.EXAMPLES
            ):
                ctx["origin"] = "example"
                ctx["template_slug"] = request.form.get("example_slug")
            elif (
                request.method == "POST"
                and request.form.get("contract_origin") == "inferred"
            ):
                ctx["origin"] = "inferred"
            else:
                ctx["origin"] = "manual"
        if request.endpoint == "dataset_edit":
            ctx["origin"] = "manual"
        if request.endpoint == "checker.save" or (
            request.endpoint in ("register", "login")
            and session.get("pending_contract_token")
        ):
            slug = (
                events.slug(request.form.get("template"))
                if request.endpoint == "checker.save"
                else None
            ) or session.get("measurement_last_slug")
            ctx["template_slug"] = slug
            ctx["origin"] = (
                "template"
                if slug in checker.TEMPLATES
                else "example"
                if slug in checker.EXAMPLES
                else "inferred"
                if slug == "inferred"
                else "checker_save"
            )
            variant = (
                request.form.get("template_variant")
                if request.endpoint == "checker.save"
                else session.get("measurement_template_variant")
            )
            ctx["template_variant"] = (
                variant
                if slug in checker.TEMPLATES
                and variant in checker.TEMPLATE_VARIANTS
                else None
            )
        if public and not app.config.get("_MEASUREMENT_PRUNED"):
            try:
                with events.connect(app.config["DB_PATH"]) as conn:
                    events.prune(conn)
                app.config["_MEASUREMENT_PRUNED"] = True
            except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
                app.logger.warning("measurement failure: %s", type(exc).__name__)

    @app.before_request
    def measurement_context():
        if request.endpoint in ("static", "healthz", "favicon"):
            return
        try:
            prepare_measurement_context()
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)

    @app.teardown_request
    def measurement_teardown(error):
        token = g.pop("measurement_token", None)
        if token is not None:
            events.context.reset(token)

    def rendered(sender, template, context, **extra):
        if request.endpoint != "checker.check" or request.method != "POST":
            return
        try:
            if template.name == "check_result.html":
                template_slug = events.slug(request.form.get("template")) or "inferred"
                filename = (
                    request.files.get("file").filename
                    if request.files.get("file")
                    else ""
                )
                ext = os.path.splitext(filename or "")[1].lower()
                g.measurement_completed = dict(
                    events.result_properties(context["result"]),
                    template_slug=template_slug,
                    file_type=ext[1:] if ext in (".csv", ".xlsx", ".json", ".ndjson") else "unknown",
                )
                if context.get("suggestion_slug"):
                    g.measurement_suggestion = context["suggestion_slug"]
            elif context.get("error"):
                message = context["error"].lower()
                failure = "other"
                if "choose a csv" in message:
                    failure = "missing_file"
                elif "busy" in message:
                    failure = "busy"
                elif (
                    "too large" in message
                    or "characters of cell text" in message
                    or "columns" in message
                    or "cells; the free checker reads up to" in message
                ):
                    failure = "too_large"
                elif "hour" in message or "wait a while" in message:
                    failure = "rate_limited"
                elif "rows" in message and (
                    "limit" in message or "more than" in message or "up to" in message
                ):
                    failure = "row_cap"
                else:
                    failure = "parse_error"
                g.measurement_failure = failure
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)

    app.extensions["measurement_render_receiver"] = rendered
    template_rendered.connect(rendered, app)

    @app.after_request
    def measurement_response(response):
        try:
            endpoint = request.endpoint
            if (
                endpoint == "checker.check"
                and response.status_code == 413
                and not hasattr(g, "measurement_token")
            ):
                # CSRF can reject the body before the normal first-request hooks.
                if not app.config.get("_DB_READY"):
                    store.init_db(app.config["DB_PATH"])
                    app.config["_DB_READY"] = True
                prepare_measurement_context()
            if request.method == "GET" and response.status_code == 200:
                page = {
                    "checker.check": "checker",
                    "checker.template_page": "template",
                    "checker.examples_index": "example",
                    "checker.example_page": "example",
                }.get(endpoint)
                if endpoint == "dashboard" and not session.get("user_id"):
                    page = "landing"
                if page:
                    template_slug = events.slug((request.view_args or {}).get("slug"))
                    ref = urlsplit(request.referrer or "")
                    host = (ref.hostname or "").lower()
                    if not request.referrer:
                        ref_class = "direct"
                    elif host == request.host.split(":")[0].lower():
                        ref_class = "internal"
                    elif any(
                        host == h or host.endswith("." + h)
                        for h in ("google.com", "bing.com", "duckduckgo.com")
                    ):
                        ref_class = "search"
                    elif any(
                        host == h or host.endswith("." + h)
                        for h in (
                            "linkedin.com",
                            "facebook.com",
                            "twitter.com",
                            "x.com",
                            "reddit.com",
                        )
                    ):
                        ref_class = "social"
                    else:
                        ref_class = "other"
                    safe_emit(
                        "checker_page_view",
                        dict(
                            page=page,
                            template_slug=template_slug,
                            referrer_class=ref_class,
                            utm_source=request.args.get("utm_source"),
                        ),
                    )
                    if page in ("template", "example"):
                        session["measurement_signup_source"] = (
                            "template_page" if page == "template" else "example_page"
                        )
                        session["measurement_template_slug"] = template_slug
                        session["measurement_template_at"] = time.time()
            if endpoint == "checker.check" and request.method == "POST":
                completed = g.get("measurement_completed")
                if completed and response.status_code == 200:
                    safe_emit("checker_run_completed", completed)
                    if g.get("measurement_suggestion"):
                        safe_emit(
                            "checker_template_suggested",
                            {"template_slug": g.measurement_suggestion},
                        )
                    session["measurement_last_slug"] = completed["template_slug"]
                    session["measurement_run_at"] = time.time()
                    # Reuse the result form's CSRF token. This adds no new cookie.
                    script = '<script nonce="' + edge.csp_nonce() + '">document.querySelectorAll(\'[data-download]\').forEach(function(b){b.addEventListener(\'click\',function(){var t=document.querySelector(\'input[name="csrf_token"]\');fetch(\'/measurement/download\',{method:\'POST\',credentials:\'same-origin\',keepalive:true,headers:{\'Content-Type\':\'application/json\',\'X-CSRFToken\':t?t.value:\'\'},body:JSON.stringify({kind:b.dataset.download,template_slug:SLUG})}).catch(function(){});});});</script>'
                    script = script.replace(
                        "SLUG", json.dumps(completed["template_slug"])
                    )
                    response.set_data(
                        response.get_data().replace(
                            b"</body>", script.encode() + b"</body>"
                        )
                    )
                elif response.status_code >= 400:
                    failure = (
                        "too_large"
                        if response.status_code == 413
                        else g.get("measurement_failure", "other")
                    )
                    safe_emit(
                        "checker_run_failed",
                        dict(
                            template_slug="unknown"
                            if response.status_code == 413
                            else (
                                events.slug(request.form.get("template")) or "inferred"
                            ),
                            failure_class=failure,
                        ),
                    )
            if endpoint == "checker.save" and session.get("pending_contract_token"):
                session["measurement_signup_source"] = "checker_save"
                session["measurement_template_slug"] = session.get(
                    "measurement_last_slug"
                )
                session["measurement_template_at"] = time.time()
        except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
            app.logger.warning("measurement failure: %s", type(exc).__name__)
        return response

    @app.route("/measurement/download", methods=["POST"])
    def measurement_download():
        if request.headers.get("Origin"):
            origin = urlsplit(request.headers["Origin"])
            # Caddy terminates HTTPS, so Flask may see an HTTP upstream request.
            if (
                origin.netloc.lower() != request.host.lower()
                or origin.scheme not in (request.scheme, "https")
                or origin.path not in ("", "/")
                or origin.query
                or origin.fragment
            ):
                abort(400)
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            abort(400)
        recent = session.get("measurement_run_at", 0)
        if (
            not isinstance(recent, (int, float))
            or not 0 <= time.time() - recent <= 1800
        ):
            abort(400)
        if payload.get("kind") not in ("clean", "bad", "violations") or payload.get(
            "template_slug"
        ) != session.get("measurement_last_slug"):
            abort(400)
        times = [
            t
            for t in session.get("measurement_download_times", [])
            if time.time() - t < 3600
        ]
        if len(times) >= 60:
            abort(429)
        session["measurement_download_times"] = times + [time.time()]
        safe_emit(
            "checker_download",
            dict(kind=payload["kind"], template_slug=payload["template_slug"]),
        )
        return "", 204

    @app.route("/admin/measurement")
    def measurement_report():
        user = store.get_user_by_id(app.config["DB_PATH"], session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        try:
            with events.connect(app.config["DB_PATH"]) as conn:
                content = events.report(conn, request.args.get("week"))
        except ValueError:
            abort(400)
        response = Response(
            "<!doctype html><title>Measurement</title><pre>"
            + str(escape(content))
            + "</pre>",
            mimetype="text/html",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/admin/ops")
    def ops_note():
        # Operator note (track BO): which key generations
        # are configured and how old the previous secret
        # is. Key ids and dates only, never secret values.
        user = store.get_user_by_id(
            app.config["DB_PATH"], session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        lines = [
            "Current key id: "
            + app.config.get("SECRET_KEY_ID",
                             store.DEFAULT_KEY_ID),
        ]
        # In-flight password checks (track CE): count
        # and oldest age only, never whose checks they
        # are, so a hung check is visible without
        # naming anyone.
        inflight, oldest_age = store.ops_reauth_inflight(
            app.config["DB_PATH"])
        lines.append(
            "Password checks in flight across all "
            "admins: " + str(inflight)
            + (f" (oldest active check "
               f"{oldest_age} seconds; checks that "
               "stop responding release their slot "
               "within 30 seconds)"
               if inflight else ""))
        # Hidden-cost guards (track CF): blocked outbound
        # work must be visible, not silent. Counts only,
        # never recipients, URLs, or secret values.
        queue_stats = jobqueue.stats(
            app.config["DB_PATH"])
        lines.append(
            "Durable job queue: "
            + str(queue_stats["pending"]) + " pending, "
            + str(queue_stats["running"]) + " running, "
            + str(queue_stats["dead"]) + " dead-letter"
            + (", oldest pending "
               + str(queue_stats["oldest_pending_seconds"])
               + " seconds"
               if queue_stats["oldest_pending_seconds"]
               is not None else "")
            + (". Dead-letter reasons: "
               + ", ".join(
                   name + " x" + str(count)
                   for name, count in sorted(
                       queue_stats["dead_errors"].items()))
               if queue_stats["dead_errors"] else "")
            + ". Webhook and scheduled-fetch jobs "
            "persist across restarts; dead-letter jobs "
            "exhausted their retries and need the "
            "endpoint or source fixed, then a fresh "
            "alert or schedule runs again. There is "
            "no manual retry button yet: fix the "
            "cause and let the next alert or schedule "
            "create a fresh job.")
        mail_counts = mailer.counters()
        lines.append(
            "Mail this process: sent "
            + str(mail_counts["sent"])
            + ", failed " + str(mail_counts["failed"])
            + ", stopped by daily cap "
            + str(mail_counts["capped"])
            + ", stopped by circuit breaker "
            + str(mail_counts["circuit_open"])
            + " (daily cap "
            + str(mailer.daily_cap()) + ")")
        pools = mailer.pool_usage()
        lines.append(
            "Mail cap usage today by pool: alert "
            + str(pools["alert"][0]) + " of "
            + str(pools["alert"][1])
            + ", other (verification and reset) "
            + str(pools["other"][0]) + " of "
            + str(pools["other"][1])
            + " daily cap")
        mail_circuit = mailer.circuit_state()
        lines.append(
            "Mail sending: "
            + ("recovery test send running after a "
               "pause; other mail is dropped, not "
               "queued, until it resolves by "
               + (mail_circuit["probe_resume"] or "")[:16]
               .replace("T", " ")
               + " UTC. If it succeeds, sending "
               "resumes; if the provider fails again, "
               "mail pauses for another 15 minutes."
               if mail_circuit.get("probe")
               else "paused until " + mail_circuit["resume"]
               + " UTC after repeated provider "
               "failures; mail blocked while paused is "
               "dropped, not queued. Reset it below "
               "once the provider problem is fixed; "
               "resetting resumes future mail and "
               "clears the failure count, but does not "
               "resend dropped mail."
               if mail_circuit["open"]
               else "sending normally"
               + (f" ({mail_circuit['failures']} of "
                  f"{mailer.CIRCUIT_FAILURES} provider "
                  "failures in the last hour; sending "
                  "pauses at "
                  f"{mailer.CIRCUIT_FAILURES})"
                  if mail_circuit["failures"] else "")))
        # Hourly-cap backfill note (track CP): fallback
        # admissions written back after a database outage,
        # count and time only, persisted with the backfill
        # so this survives a restart.
        backfill = monitor.last_webhook_backfill(
            app.config["DB_PATH"])
        lines.append(
            "Webhook hourly-cap backfill: "
            + (str(backfill[0])
               + " fallback admission"
               + ("" if backfill[0] == 1 else "s")
               + " written back at "
               + backfill[1][:16].replace("T", " ")
               + " UTC; the persisted hourly caps "
               "include them, so a dataset already at "
               "its cap stays stopped until its hour "
               "passes. No action needed."
               + (f" {backfill[2]} older fallback "
                  "admission"
                  + ("" if backfill[2] == 1 else "s")
                  + " had already aged out of the "
                  "hour and were not written back."
                  if len(backfill) > 2 and backfill[2]
                  else "")
               if backfill else
               "none recorded. Admissions granted "
               "while the database is unreachable are "
               "written back into the persisted hourly "
               "caps on recovery and noted here."))
        # Backfill history (track CR): the last ten
        # recovery events, newest first, count and time
        # only.
        for event in monitor.webhook_backfill_history(
                app.config["DB_PATH"])[1:]:
            lines.append(
                "Earlier backfill: "
                + str(event[0]) + " fallback admission"
                + ("" if event[0] == 1 else "s")
                + " written back at "
                + event[1][:16].replace("T", " ")
                + " UTC"
                + (f"; {event[2]} older admission"
                   + ("" if event[2] == 1 else "s")
                   + " aged out and were not written "
                   "back."
                   if len(event) > 2 and event[2]
                   else "."))
        # Lifetime total (track CY): pruning the
        # history to ten events never loses the count.
        if backfill and len(backfill) > 4:
            lines.append(
                "Backfill recorded total: "
                + str(backfill[3]) + " backfill event"
                + ("" if backfill[3] == 1 else "s")
                + ", " + str(backfill[4])
                + " fallback admission"
                + ("" if backfill[4] == 1 else "s")
                + " written back in total since "
                "tracking began; events pruned before "
                "then are not counted. The list above "
                "shows the last ten events.")
        # Signing overlap counts (track DF): expired
        # previous secrets stop signing at their
        # scheduled end; the daily purge removes them
        # from the live database. Counts only. Purge
        # visibility (track DJ): last run, oldest
        # expired age, and a stuck-scheduler warning,
        # so a quiet purge and a dead scheduler no
        # longer look the same.
        overlap = store.signing_overlap_purge_status(
            app.config["DB_PATH"])

        def _age_text(seconds):
            if seconds < 3600:
                value = max(1, seconds // 60)
                unit = "minute"
            elif seconds < 86400:
                value = seconds // 3600
                unit = "hour"
            else:
                value = seconds // 86400
                unit = "day"
            return (str(value) + " " + unit
                    + ("" if value == 1 else "s"))

        if overlap is None:
            lines.append(
                "Webhook signing rotation overlaps: "
                "counts unavailable; the signing "
                "table is missing, which needs "
                "operator attention.")
        else:
            lines.append(
                "Webhook signing rotation overlaps: "
                + str(overlap["active"])
                + " active, "
                + str(overlap["expired_pending"])
                + " expired awaiting the daily purge"
                + (" (oldest expired "
                   + _age_text(overlap[
                       "oldest_expired_age_seconds"])
                   + " ago, at "
                   + overlap["oldest_expired_until"][:16]
                   .replace("T", " ")
                   + " UTC)"
                   if overlap["expired_pending"]
                   else "")
                + ". Signing with a previous secret "
                "stops at its scheduled end; the "
                "purge only clears the stored copy "
                "from live records afterwards, "
                "within about a day. Backups taken "
                "before removal still hold them, "
                "encrypted, until those backups "
                "rotate out. Each expiry is recorded "
                "in the audit log as "
                "webhook_signing_overlap_expired, "
                "naming the dataset, so one "
                "dataset's expiry can be checked "
                "there (the audit log is in the "
                "account export)."
                + ("" if (overlap["stuck"]
                          or overlap["heartbeat_stale"]
                          or overlap["no_expiry"]
                          or overlap["interrupted"]
                          or overlap["in_progress"])
                   else " No action needed."))
            lines.append(
                "Webhook signing overlap purge: "
                + ("last completed "
                   + overlap["last_purge_at"][:16]
                   .replace("T", " ")
                   + " UTC and removed "
                   + str(overlap["last_purge_count"])
                   + " expired secret"
                   + ("" if overlap["last_purge_count"]
                      == 1 else "s") + "."
                   if overlap["last_purge_at"] else
                   "no run recorded yet; the daily "
                   "purge records its time and count "
                   "here after it first runs."))
            if overlap["in_progress"]:
                lines.append(
                    "Webhook signing overlap purge: "
                    "a run started "
                    + overlap["run_started_at"][:16]
                    .replace("T", " ")
                    + " UTC is in progress and has "
                    "removed "
                    + str(overlap["run_purged"])
                    + " expired secret"
                    + ("" if overlap["run_purged"]
                       == 1 else "s")
                    + " in "
                    + str(overlap["run_batches"])
                    + " batch"
                    + ("" if overlap["run_batches"]
                       == 1 else "es")
                    + " so far.")
            if overlap["interrupted"]:
                lines.append(
                    "Warning: a webhook signing "
                    "overlap purge started "
                    + overlap["run_started_at"][:16]
                    .replace("T", " ")
                    + " UTC, removed "
                    + str(overlap["run_purged"])
                    + " expired secret"
                    + ("" if overlap["run_purged"]
                       == 1 else "s")
                    + " in "
                    + str(overlap["run_batches"])
                    + " batch"
                    + ("" if overlap["run_batches"]
                       == 1 else "es")
                    + ", and did not finish, so that "
                    "run was interrupted. Signing "
                    "already stopped at each "
                    "scheduled end and current "
                    "signing with the active secret "
                    "is unaffected; only removal of "
                    "the stored copies is delayed. "
                    + ("Automatic hourly retries "
                       "are used up ("
                       + str(overlap["run_retries"])
                       + " of "
                       + str(overlap["max_retries"])
                       + "); check the app log for "
                       "signing_overlap_purge_error, "
                       "fix the cause, and restart "
                       "the app to resume, or wait "
                       "for the next daily purge."
                       if overlap[
                           "retries_exhausted"]
                       else "It will retry "
                       "automatically within the "
                       "hour ("
                       + str(overlap["run_retries"])
                       + " of "
                       + str(overlap["max_retries"])
                       + " hourly retries used); no "
                       "manual action is needed "
                       "unless this warning is still "
                       "here once the retries are "
                       "used up, in which case check "
                       "the app log "
                       "for "
                       "signing_overlap_purge_error."))
            elif overlap["stuck"]:
                lines.append(
                    "Warning: expired signing "
                    "secrets are waiting and the "
                    "daily purge "
                    + ("has no recorded run; if this "
                       "deployment is more than 36 "
                       "hours old, the scheduler may "
                       "be stuck"
                       if not overlap["last_purge_at"]
                       else "last completed "
                       + _age_text(overlap[
                           "last_purge_age_seconds"])
                       + " ago"
                       + (" but left an older expired "
                          "secret behind, so the purge "
                          "itself may be failing"
                          if overlap["missed_by_purge"]
                          else ", over the 36-hour "
                          "limit, so the scheduler "
                          "may be stuck"))
                    + ". Signing already stopped "
                    "at each scheduled end; only "
                    "removal of the stored copies is "
                    "delayed. Check that the app "
                    "process and its scheduler are "
                    "running, and look for "
                    "signing_overlap_purge_error in "
                    "the app log.")
            elif overlap["heartbeat_stale"]:
                lines.append(
                    "Warning: the daily signing "
                    "overlap purge "
                    + ("recorded a time that does "
                       "not parse or is in the "
                       "future, which needs operator "
                       "attention."
                       if overlap["degraded_time"]
                       else "last completed "
                       + _age_text(overlap[
                           "last_purge_age_seconds"])
                       + " ago, over the 36-hour "
                       "limit, so the scheduler may "
                       "be stuck even though no "
                       "expired secrets are waiting "
                       "yet. Check that the app "
                       "process and its scheduler are "
                       "running."))
            if overlap["no_expiry"]:
                lines.append(
                    "Warning: "
                    + str(overlap["no_expiry"])
                    + " previous signing secret"
                    + ("" if overlap["no_expiry"] == 1
                       else "s")
                    + " stored with no overlap end "
                    "time, so the daily purge cannot "
                    "expire "
                    + ("it" if overlap["no_expiry"] == 1
                       else "them")
                    + ". Rotate or revoke signing "
                    "on the affected dataset to "
                    "clear the stored copy.")
        mail_used, mail_cap = mailer.usage()
        if mail_cap and mail_used >= mail_cap * 0.8:
            lines.append(
                "Warning: mail is at " + str(mail_used)
                + " of " + str(mail_cap)
                + " sends today. At the cap, mail stops "
                "until 00:00 UTC and blocked mail is "
                "dropped, not queued.")
        # Backup status (track DQ): last local snapshot
        # and last encrypted off-host push, from the
        # status file the backup scripts maintain.
        # Times and names only, never secrets. A stale
        # or missing off-host copy warns, because a
        # backup that only exists on this host does
        # not survive losing the host.
        backup_status_path = os.environ.get(
            "DATAWATCH_BACKUP_STATUS_PATH", "").strip()
        backup_status = {}
        if backup_status_path:
            try:
                with open(backup_status_path,
                          encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    backup_status = loaded
            except (OSError, ValueError):
                backup_status = {}

        def _backup_age_hours(stamp):
            try:
                parsed = datetime.datetime.strptime(
                    stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
                        tzinfo=datetime.timezone.utc)
            except (TypeError, ValueError):
                return None
            delta = (datetime.datetime.now(
                datetime.timezone.utc) - parsed)
            return delta.total_seconds() / 3600

        last_local = backup_status.get("last_local_at")
        last_offhost = backup_status.get("last_offhost_at")
        local_age = _backup_age_hours(last_local)
        offhost_age = _backup_age_hours(last_offhost)
        lines.append(
            "Backups: last local snapshot "
            + (last_local[:16].replace("T", " ")
               + " UTC" if last_local else
               "not recorded")
            + "; last encrypted off-host copy "
            + (last_offhost[:16].replace("T", " ")
               + " UTC" if last_offhost else
               "not recorded")
            + ".")
        if offhost_age is None:
            lines.append(
                "Warning: no encrypted off-host backup "
                "copy is recorded. Backups on this host "
                "only do not survive losing the host; "
                "approve a destination and set the "
                "off-host backup command and passphrase "
                "in the backup environment (see "
                "docs/offhost-backup.md).")
        elif offhost_age > 36:
            lines.append(
                "Warning: the last encrypted off-host "
                "backup copy is over 36 hours old. "
                "Check the backup job and its "
                "destination; local snapshots alone do "
                "not survive losing this host.")
        elif local_age is not None and local_age > 36:
            lines.append(
                "Warning: the last local backup "
                "snapshot is over 36 hours old. Check "
                "the backup job.")
        # Backup job run state (track EA): last run
        # time and result from the same status file.
        last_run = backup_status.get("last_run_at")
        last_result = backup_status.get("last_result")
        if last_run or last_result:
            run_line = (
                "Backup job: last run "
                + (last_run[:16].replace("T", " ")
                   + " UTC" if last_run else
                   "not recorded")
                + ", result "
                + (last_result if last_result in
                   ("ok", "failed") else "not recorded")
                + ".")
            lines.append(run_line)
            run_age = _backup_age_hours(last_run)
            if run_age is not None and run_age > 36:
                lines.append(
                    "Warning: the last backup job run "
                    "is over 36 hours old. The nightly "
                    "job may have stopped; check cron "
                    "and the backup log.")
            if last_result == "failed":
                stage = backup_status.get(
                    "last_error_stage", "")
                lines.append(
                    "Warning: the last backup job run "
                    "failed"
                    + (" at stage " + stage
                       if stage else "")
                    + ". Check the backup log; a "
                    "failure alert is sent only when "
                    "the alert webhook is configured "
                    "(see docs/backup-job.md).")
        else:
            lines.append(
                "Backup job: no run recorded yet. "
                "The nightly job records each run "
                "once wired (see docs/backup-job.md).")
        # Request body cap (tracks DW/DX): both caps
        # live; the app cap answers declared-length
        # oversize first, so say so plainly.
        lines.append(
            "Request body cap: the app refuses request "
            "bodies over 5 MB before application "
            "processing (live). "
            "The 8 MB edge cap was applied to the live "
            "Caddyfile on Dec 15, 2026 and verified "
            "(adapted config max_size 8000000); the app "
            "cap answers declared-length oversize "
            "first, and the edge cap bounds body "
            "reading before the app (see "
            "docs/edge-body-cap.md).")
        if app.config.get("SECRET_KEY_PREVIOUS"):
            env_since = app.config.get(
                "SECRET_KEY_PREVIOUS_SINCE", "")
            corrected_since = \
                store.corrected_previous_secret_since(
                    app.config["DB_PATH"],
                    app.config["SECRET_KEY_PREVIOUS"])
            since = corrected_since or env_since
            age = store.previous_secret_age_days(since)
            lines.append(
                "Previous key id: "
                + app.config.get(
                    "SECRET_KEY_PREVIOUS_ID",
                    store.DEFAULT_PREVIOUS_KEY_ID))
            lines.append(
                "Previous secret since: "
                + (since or "not recorded")
                + (f" (corrected from {env_since}; fix "
                   "DATAWATCH_SECRET_PREVIOUS_SINCE to "
                   "match)" if corrected_since else ""))
            lines.append(
                "Previous secret age: "
                + (f"{age} days" if age is not None
                   else "unknown (record the rotation "
                   "date)"))
            if age is None:
                # No recorded date (track BP): the stored
                # first sighting starts a grace clock, and
                # past it the previous secret is overdue
                # here and stops verifying at fourteen
                # days from that sighting.
                first_seen = \
                    store.record_previous_secret_sighting(
                        app.config["DB_PATH"],
                        app.config["SECRET_KEY_PREVIOUS"],
                        app.config.get(
                            "SECRET_KEY_PREVIOUS_ID",
                            store.DEFAULT_PREVIOUS_KEY_ID))
                seen_age = \
                    store.previous_secret_age_days(
                        first_seen)
                lines.append(
                    "Rotation date unknown; previous "
                    "secret first observed: "
                    + first_seen
                    + f" ({seen_age} days ago). This is "
                    "not the rotation date.")
                seen_date = store.parse_previous_since(
                    first_seen)
                if seen_date is not None:
                    lines.append(
                        "Verification stops and startup "
                        "refuses after: "
                        + (seen_date.date()
                           + datetime.timedelta(
                               days=store
                               .PREVIOUS_SECRET_REFUSE_DAYS)
                           ).isoformat()
                        + " UTC unless the rotation date "
                        "is recorded or the override is "
                        "set. Forms opened before rotation "
                        "then need a reload; remove the "
                        "previous secret from the "
                        "environment to finish.")
                if seen_age is not None and seen_age > \
                        store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS:
                    lines.append(
                        "Status: OVERDUE, no rotation "
                        "date recorded past the "
                        f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
                        "-day grace. Record "
                        "DATAWATCH_SECRET_PREVIOUS_SINCE "
                        "or remove the previous secret; "
                        "it stops verifying fourteen "
                        "days after first sighting.")
                else:
                    lines.append(
                        "Status: in grace, record "
                        "DATAWATCH_SECRET_PREVIOUS_SINCE "
                        "within "
                        f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
                        " days of first sighting.")
            since_date = store.parse_previous_since(since)
            if since_date is not None:
                remove_by = since_date.date() + \
                    datetime.timedelta(
                        days=store
                        .PREVIOUS_SECRET_WARN_DAYS)
                refuse_after = since_date.date() + \
                    datetime.timedelta(
                        days=store
                        .PREVIOUS_SECRET_REFUSE_DAYS)
                lines.append(
                    "Remove previous secret by: "
                    + remove_by.isoformat())
                lines.append(
                    "Startup refuses after: "
                    + refuse_after.isoformat()
                    + " without the override")
                if age is not None:
                    lines.append(
                        "Status: "
                        + ("overdue" if age > store
                           .PREVIOUS_SECRET_WARN_DAYS
                           else "in window"))
            lines.append(
                "Current and previous values differ: yes")
            override_until = app.config.get(
                "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL", "")
            override_on = \
                store.previous_override_effective(
                    app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE"),
                    override_until)
            lines.append(
                "Previous secret override: "
                + ("ON, active exception, remove with "
                   "the previous secret"
                   + (f"; expires {override_until}"
                      if override_until else
                      "; no expiry recorded, set "
                      "DATAWATCH_SECRET_PREVIOUS_"
                      "OVERRIDE_UNTIL")
                   if override_on
                   else "EXPIRED on " + override_until
                   + ", refusal and live cutoff apply"
                   if app.config.get(
                       "SECRET_KEY_PREVIOUS_OVERRIDE")
                   and override_until
                   else "off"))
            expiry_date = store.parse_previous_since(
                override_until)
            far_expiry = expiry_date is not None and (
                expiry_date.date()
                - datetime.datetime.now(
                    datetime.timezone.utc).date()).days \
                > store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
            if override_on and (not override_until
                                or far_expiry):
                # Override with no expiry, or one so far
                # out it may as well be none (track BR):
                # past thirty days from the earliest basis
                # date the wording escalates, since nothing
                # else will end this exception soon.
                first_seen = \
                    store.record_previous_secret_sighting(
                        app.config["DB_PATH"],
                        app.config["SECRET_KEY_PREVIOUS"],
                        app.config.get(
                            "SECRET_KEY_PREVIOUS_ID",
                            store.DEFAULT_PREVIOUS_KEY_ID))
                basis_ages = [
                    basis for basis in (
                        age,
                        store.previous_secret_age_days(
                            first_seen))
                    if basis is not None]
                if basis_ages and max(basis_ages) > \
                        store.PREVIOUS_OVERRIDE_ESCALATION_DAYS:
                    lines.append(
                        "Status: OVERRIDE LONG-RUNNING, "
                        "the previous secret has been "
                        f"configured {max(basis_ages)} days "
                        "with an override that has "
                        + ("no expiry"
                           if not override_until else
                           f"an expiry far out "
                           f"({override_until})")
                        + ", so nothing will end this "
                        "exception soon on its own. Remove "
                        "the "
                        "previous secret and the override, "
                        "or set "
                        "DATAWATCH_SECRET_PREVIOUS_"
                        "OVERRIDE_UNTIL to a near date.")
            lines.append(
                "Previous secret verifying now: "
                + ("yes" if store
                   .previous_secret_for_verification(
                       app.config["DB_PATH"],
                       app.config["SECRET_KEY_PREVIOUS"],
                       since,
                       override=app.config.get(
                           "SECRET_KEY_PREVIOUS_OVERRIDE",
                           False),
                       override_until=override_until,
                       previous_key_id=app.config.get(
                           "SECRET_KEY_PREVIOUS_ID",
                           store.DEFAULT_PREVIOUS_KEY_ID))
                   else "no, past the fourteen-day "
                   "limit in this running process"))
            lines.append(
                "Overdue alerts: "
                + ("configured, one a day to "
                   "DATAWATCH_OPS_WEBHOOK_URL once the "
                   "previous secret passes seven days"
                   if app.config.get("OPS_WEBHOOK_URL")
                   else "not configured; set "
                   "DATAWATCH_OPS_WEBHOOK_URL to get one "
                   "plain alert a day once the previous "
                   "secret passes seven days"))
            snoozed_until = store\
                .previous_secret_alert_snoozed_until(
                    app.config["DB_PATH"],
                    app.config["SECRET_KEY_PREVIOUS"])
            lines.append(
                "Overdue alert snooze: "
                + (f"snoozed through {snoozed_until} UTC; "
                   "the alert resumes the next day. The "
                   "fourteen-day cutoff is unaffected."
                   if snoozed_until else "not snoozed"))
            lines.append(
                "Cleanup removes DATAWATCH_SECRET_"
                "PREVIOUS, DATAWATCH_SECRET_PREVIOUS_"
                "KEY_ID, DATAWATCH_SECRET_PREVIOUS_"
                "SINCE, and any override together, "
                "then restart.")
        else:
            lines.append(
                "Previous secret: not configured "
                "(no rotation window open)")
            if app.config.get(
                    "SECRET_KEY_PREVIOUS_SINCE") or \
                    app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE") or \
                    app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE_"
                        "UNTIL"):
                lines.append(
                    "Leftover previous-secret date or "
                    "override is set without a previous "
                    "secret. Remove it so the next "
                    "rotation does not inherit it.")
        token = escape(generate_csrf())
        forms = (
            '<form method="post" '
            'action="/admin/ops/reset-mail-circuit">'
            f'<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            "<p>Reset the mail pause. Use this once "
            "the provider problem is fixed so future "
            "mail resumes now instead of at the end "
            "of the pause; dropped mail is not "
            "resent. The daily cap still stops "
            "volume, and the reset is audited.</p>"
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            "required></label> "
            '<button type="submit">'
            "Reset mail pause"
            "</button></p></form>")
        if app.config.get("SECRET_KEY_PREVIOUS"):
            forms += (
                '<form method="post" '
                'action="/admin/ops/snooze">'
                f'<input type="hidden" name="csrf_token" '
                f'value="{token}">'
                "<p>Snooze the daily overdue alert for "
                "this previous secret. Snoozing silences "
                "the webhook reminder only; it does not "
                "extend verification, silence this page, "
                "or prevent startup refusal past "
                "fourteen days.</p><p>Snooze for "
                '<label><input type="radio" name="days" '
                'value="1" checked> 1 day</label> '
                '<label><input type="radio" name="days" '
                'value="3"> 3 days</label> '
                '<label><input type="radio" name="days" '
                'value="7"> 7 days</label></p>'
                "<p>Snoozing cannot cover the final two "
                "days before the fourteen-day cutoff "
                "unless the override is on. With the "
                "override on, the previous secret also "
                "keeps verifying past fourteen days, so "
                "snoozing then silences the last "
                "escalation.</p>"
                '<p><label>Confirm your password '
                '<input type="password" name="password" '
                'autocomplete="current-password" '
                "required></label> "
                '<button type="submit">Snooze alert'
                "</button></p></form>"
                '<form method="post" '
                'action="/admin/ops/correct-since">'
                f'<input type="hidden" name="csrf_token" '
                f'value="{token}">'
                "<p>Correct the rotation date if "
                "DATAWATCH_SECRET_PREVIOUS_SINCE was "
                "recorded too old. The corrected date "
                "cannot be later than the first sighting, "
                "the first day this deployment saw this "
                "secret configured. The correction takes "
                "effect immediately and persists across "
                "restarts until the environment variable "
                "is fixed to match; moving the date "
                "earlier can stop verification at once "
                "past fourteen days."
                "</p>"
                '<p><label>Corrected date '
                '<input type="date" name="corrected_since" '
                "required></label> "
                "<label>Reason "
                '<input type="text" name="reason" '
                'maxlength="200" required></label></p>'
                '<p><label>Confirm your password '
                '<input type="password" name="password" '
                'autocomplete="current-password" '
                "required></label> "
                '<button type="submit">Save correction'
                "</button></p></form>")
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            + str(escape("\n".join(lines)))
            + "</pre>" + forms,
            mimetype="text/html",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    def _ops_admin():
        user = store.get_user_by_id(
            app.config["DB_PATH"], session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        return user

    # Step-up re-auth (track BV): snoozing the overdue
    # alert and correcting the rotation date change how
    # long a retired secret stays trusted, so both ask
    # for the admin password again. Failures are rate
    # limited per admin in the database and
    # audited.
    def _ops_retry_form(action, locked=False):
        """Rebuild the submitted ops form with its values
        kept (track BX), so a failed or locked password
        check does not lose the snooze length or the
        corrected date and reason. The password field is
        always blank."""
        token = escape(generate_csrf())
        if action == "reset_mail_circuit":
            return (
                '<form method="post" '
                'action="/admin/ops/reset-mail-circuit">'
                '<input type="hidden" name="csrf_token" '
                f'value="{token}">'
                "<p>Reset the mail pause. Dropped mail "
                "is not resent.</p>"
                '<p><label>Confirm your password '
                '<input type="password" name="password" '
                'autocomplete="current-password" '
                + ("disabled" if locked else "required")
                + "></label> "
                '<button type="submit"'
                + (" disabled" if locked else "")
                + ">Reset mail pause"
                "</button></p></form>")
        if action == "snooze":
            days = request.form.get("days", "")
            radios = "".join(
                '<label><input type="radio" name="days" '
                f'value="{value}"'
                + (" checked" if days == str(value)
                   else "")
                + f"> {value} day"
                + ("s" if value > 1 else "")
                + "</label> "
                for value in (1, 3, 7))
            return (
                '<form method="post" '
                'action="/admin/ops/snooze">'
                '<input type="hidden" name="csrf_token" '
                f'value="{token}">'
                f"<p>Snooze for {radios}</p>"
                '<p><label>Confirm your password '
                '<input type="password" name="password" '
                'autocomplete="current-password" '
                + ("disabled" if locked else "required")
                + "></label> "
                '<button type="submit"'
                + (" disabled" if locked else "")
                + ">Snooze alert"
                "</button></p></form>")
        return (
            '<form method="post" '
            'action="/admin/ops/correct-since">'
            '<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            '<p><label>Corrected date '
            '<input type="date" name="corrected_since" '
            'value="'
            + str(escape(request.form.get(
                "corrected_since", "")))
            + '" required></label> '
            "<label>Reason "
            '<input type="text" name="reason" '
            'maxlength="200" value="'
            + str(escape(request.form.get("reason", "")))
            + '" required></label></p>'
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            + ("disabled" if locked else "required")
            + "></label> "
            '<button type="submit"'
            + (" disabled" if locked else "")
            + ">Save correction"
            "</button></p></form>")

    def _ops_reauth(user, action):
        # The failure limit lives in the database
        # (track BX), so restarting the app cannot
        # reset it.
        db_path = app.config["DB_PATH"]
        # Same hashed client-address key as the login
        # throttle (track BY): trusted forwarded address
        # handling lives in edge.client_ip.
        ip_key = hashlib.sha256(
            ("ops-ip:" + edge.client_ip()).encode(
                "utf-8")).hexdigest()
        spray_scope, spray_unlock = \
            store.ops_reauth_spray_locked(db_path, ip_key)
        if spray_scope:
            store.audit_ops_reauth_spray_lock(
                db_path, user["id"], action, spray_scope)
            where = (
                "from this network address"
                if spray_scope == "ip" else
                "across all admin accounts")
            response = Response(
                "<!doctype html><title>Ops</title><pre>"
                "Too many failed password checks "
                + where
                + ". Password confirmation for ops "
                "actions is locked until "
                + (spray_unlock or "15 minutes from the "
                   "first failure")
                + "; attempts during the lock do not "
                "extend it. The limit is shared across "
                "ops actions, so failed checks for one "
                "action count toward the others. Your "
                "session and signing in "
                "are not affected. If you did not make "
                "these attempts, review recent account "
                "activity. Your entries are kept below; "
                "refresh this page once the lock ends, "
                "check them, and resubmit.</pre>"
                + _ops_retry_form(action, locked=True)
                + '<p><a href="/admin/ops">Back to the '
                "ops page</a></p>",
                mimetype="text/html", status=429)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Retry-After"] = "900"
            return response
        if store.ops_reauth_locked(db_path, user["id"]):
            _count, unlock = \
                store.ops_reauth_failures_in_window(
                    db_path, user["id"])
            response = Response(
                "<!doctype html><title>Ops</title><pre>"
                "Too many failed or interrupted password "
                "checks. Closing, refreshing, or losing "
                "connection during a check counts as "
                "interrupted after a small allowance. "
                "Password confirmation for ops actions "
                "is locked until "
                + (unlock or "15 minutes from the first "
                   "failure")
                + "; attempts during the lock do not "
                "extend it. The limit is shared across "
                "ops actions, so failed checks for one "
                "action count toward the others. Your "
                "session and signing in "
                "are not affected. If the rotation date "
                "itself is wrong, fixing "
                "DATAWATCH_SECRET_PREVIOUS_SINCE in the "
                "environment and restarting works "
                "without this page. Your entries are "
                "kept below; check them before "
                "resubmitting once the lock ends.</pre>"
                + _ops_retry_form(action, locked=True)
                + '<p><a href="/admin/ops">Back to the '
                "ops page</a></p>",
                mimetype="text/html", status=429)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Retry-After"] = "900"
            return response
        # Reserve an attempt slot before verification
        # (track BY review): the reservation holds an
        # in-flight slot while the password check runs
        # (track CE), so parallel guesses cannot burst
        # past the in-flight caps before failures are
        # recorded, and hung checks never become a
        # failure lockout.
        reserved = store.record_ops_reauth_failure(
            db_path, user["id"], ip_key=ip_key,
            reserve=True)
        if reserved is None:
            # Separate a busy refusal from a lockout
            # (track CE): if no failure cap is hit, the
            # in-flight slots are full of checks still
            # running or hung, and waiting half a
            # minute is the whole remedy.
            spray_scope, _unlock = \
                store.ops_reauth_spray_locked(
                    db_path, ip_key)
            if not spray_scope and not \
                    store.ops_reauth_locked(
                        db_path, user["id"]):
                store.audit_ops_reauth_inflight_refusal(
                    db_path, user["id"], action)
                scope = store.ops_reauth_inflight_scope(
                    db_path, user["id"], ip_key)
                where = {
                    "admin": "for your account",
                    "ip": "from this network address",
                    "global": "across all admin "
                              "accounts",
                }.get(scope, "")
                retry_at = (
                    datetime.datetime.now(
                        datetime.timezone.utc)
                    + datetime.timedelta(seconds=30)
                ).strftime("%H:%M:%S UTC")
                response = Response(
                    "<!doctype html><title>Ops</title>"
                    "<pre>Too many password checks are "
                    "already in flight"
                    + (f" {where}" if where else "")
                    + ". This is not a lockout and does "
                    "not count toward your "
                    "password-failure limit: checks that "
                    "stop responding release their slot "
                    "within 30 seconds. Try again after "
                    + retry_at
                    + "; retrying sooner does not extend "
                    "the wait. Your entries below are "
                    "kept; only the password needs "
                    "typing again. Your session and "
                    "signing in are not affected."
                    "</pre>"
                    + _ops_retry_form(action)
                    + '<p><a href="/admin/ops">Back to '
                    "the ops page</a></p>",
                    mimetype="text/html", status=429)
                response.headers["Cache-Control"] = \
                    "no-store"
                response.headers["Retry-After"] = "30"
                return response
            response = Response(
                "<!doctype html><title>Ops</title><pre>"
                "Too many failed or interrupted password "
                "checks. Password confirmation for ops "
                "actions is locked for up to "
                "15 minutes; attempts during the lock "
                "do not extend it. Your session and "
                "signing in are not affected. Your "
                "entries are kept below; refresh this "
                "page once the lock ends, check them, "
                "and resubmit.</pre>"
                + _ops_retry_form(action, locked=True)
                + '<p><a href="/admin/ops">Back to the '
                "ops page</a></p>",
                mimetype="text/html", status=429)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Retry-After"] = "900"
            return response
        # Heartbeat the reservation lease while the
        # password check runs (track CC): a slow verify
        # under load keeps its slot instead of expiring
        # and admitting an extra guessing wave. The
        # store bounds the total extension, and a failed
        # heartbeat never blocks the check itself.
        heartbeat_stop = threading.Event()

        def _heartbeat():
            while not heartbeat_stop.wait(10):
                try:
                    extended = \
                        store.heartbeat_ops_reauth_reservation(
                            db_path, reserved)
                except sqlite3.Error:
                    # Transient lock contention is the
                    # plausible stall (track CE review):
                    # retry on the next tick instead of
                    # giving up the lease.
                    continue
                if not extended:
                    # Lease bound reached or reservation
                    # settled: nothing left to extend.
                    break

        heartbeat_thread = threading.Thread(
            target=_heartbeat, daemon=True)
        heartbeat_thread.start()
        try:
            password_ok = auth.verify_password(
                request.form.get("password", ""),
                user["password_hash"])
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=5)
        if not password_ok:
            # The reserved slot becomes a recorded
            # failure for the full window (track CA);
            # unconfirmed reservations expire in half
            # a minute, so a crash mid-check is cheap.
            store.confirm_ops_reauth_failure(
                db_path, reserved, user_id=user["id"],
                ip_key=ip_key)
            store.audit_ops_reauth_failure(
                db_path, user["id"], action)
            failures, _unlock = \
                store.ops_reauth_failures_in_window(
                    db_path, user["id"])
            left = max(
                0, store.OPS_REAUTH_LIMIT - failures)
            response = Response(
                "<!doctype html><title>Ops</title><pre>"
                "That password did not match, so nothing "
                "was saved. Your entries are kept "
                "below; only the password needs typing "
                "again. "
                + (f"{left} attempt"
                   + ("s" if left != 1 else "")
                   + " left before a 15-minute lock."
                   if left else
                   "That was the last attempt; password "
                   "confirmation is now locked for "
                   "15 minutes.")
                + "</pre>"
                + _ops_retry_form(action)
                + '<p><a href="/admin/ops">Back to the '
                "ops page</a></p>",
                mimetype="text/html", status=403)
            response.headers["Cache-Control"] = "no-store"
            return response
        store.release_ops_reauth_attempt(
            db_path, reserved)
        store.reset_ops_reauth_failures(
            db_path, user["id"],
            before_row_id=reserved)
        return None

    @app.route("/admin/ops/reset-mail-circuit",
               methods=["POST"])
    def ops_reset_mail_circuit():
        # Operator reset (track CL): admin only, audited
        # in mailer.reset_circuit with the actor. Step-up
        # password (track CN) through the same limiter as
        # snooze and correction, so a stolen admin
        # session cannot reopen mail sending alone.
        user = _ops_admin()
        refused = _ops_reauth(user, "reset_mail_circuit")
        if refused is not None:
            return refused
        mailer.reset_circuit(actor_user_id=user["id"])
        return redirect("/admin/ops")

    @app.route("/admin/ops/snooze", methods=["POST"])
    def ops_snooze():
        user = _ops_admin()
        if not app.config.get("SECRET_KEY_PREVIOUS"):
            abort(404)
        refused = _ops_reauth(user, "snooze")
        if refused is not None:
            return refused
        try:
            days = int(request.form.get("days", ""))
        except ValueError:
            days = 0
        until = store.snooze_previous_secret_alert(
            app.config["DB_PATH"],
            app.config["SECRET_KEY_PREVIOUS"],
            app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
            days=days, actor_user_id=user["id"],
            since_text=app.config.get(
                "SECRET_KEY_PREVIOUS_SINCE", ""),
            override=app.config.get(
                "SECRET_KEY_PREVIOUS_OVERRIDE", False),
            override_until=app.config.get(
                "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL",
                ""))
        if not until:
            response = Response(
                "<!doctype html><title>Ops</title><pre>"
                "That snooze was not saved. Either the "
                "seven-day total snooze limit for this "
                "secret is used up, or the snooze would "
                "cover the final two days before the "
                "fourteen-day cutoff, which needs the "
                "override. Try a shorter snooze, or "
                "remove the previous secret instead."
                "</pre>"
                '<p><a href="/admin/ops">Back to the '
                "ops page</a></p>",
                mimetype="text/html", status=400)
            response.headers["Cache-Control"] = "no-store"
            return response
        return redirect("/admin/ops")

    @app.route("/admin/ops/correct-since",
               methods=["POST"])
    def ops_correct_since():
        user = _ops_admin()
        if not app.config.get("SECRET_KEY_PREVIOUS"):
            abort(404)
        refused = _ops_reauth(user, "correct_since")
        if refused is not None:
            return refused
        ok, error = store.correct_previous_secret_since(
            app.config["DB_PATH"],
            app.config["SECRET_KEY_PREVIOUS"],
            app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
            corrected_since=request.form.get(
                "corrected_since", ""),
            reason=request.form.get("reason", ""),
            actor_user_id=user["id"])
        if not ok:
            response = Response(
                "<!doctype html><title>Ops</title><pre>"
                + str(escape(error))
                + '</pre><p><a href="/admin/ops">Back to '
                "the ops page</a></p>",
                mimetype="text/html", status=400)
            response.headers["Cache-Control"] = "no-store"
            return response
        return redirect("/admin/ops")

    return safe_emit


def create_app(db_path=None):
    if db_path is None:
        # DATAWATCH_DB lets the deployed container keep its database on
        # the persistent volume (/data) instead of the app directory.
        db_path = os.environ.get("DATAWATCH_DB") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data", "datawatch.db"
        )

    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    monitor.public_origin()
    app = Flask(__name__)
    # Process start for deploy-grace scoping (track CE):
    # only reservations older than this settle free.
    app.config["_STARTED_AT"] = time.time()
    secret = os.environ.get("DATAWATCH_SECRET")
    if not secret:
        secret = secrets.token_hex(32)
        app.logger.warning(
            "DATAWATCH_SECRET is not set; using an ephemeral secret "
            "(sessions will not survive a restart)."
        )
    app.config["SECRET_KEY"] = secret
    # Secret rotation window (track BJ): the previous secret
    # only verifies create tokens and claim fingerprints
    # issued before rotation; new ones always use the
    # current secret and its key id. Remove the previous
    # pair after seven days, the longest token/claim life.
    app.config["SECRET_KEY_PREVIOUS"] = os.environ.get(
        "DATAWATCH_SECRET_PREVIOUS", "")
    # Ops webhook for previous-secret overdue alerts
    # (track BR); monitor reads the env var directly, this
    # copy only lets the ops page say whether alerts are
    # configured. The URL itself is never rendered.
    app.config["OPS_WEBHOOK_URL"] = os.environ.get(
        "DATAWATCH_OPS_WEBHOOK_URL", "")
    # Blank means unset: deploy templates often define
    # variables empty, and the defaults are the documented
    # fresh-install labels. Surrounding whitespace (a stray
    # carriage return from an env file) is trimmed; inner
    # whitespace still refuses below.
    app.config["SECRET_KEY_ID"] = os.environ.get(
        "DATAWATCH_SECRET_KEY_ID", "").strip() \
        or store.DEFAULT_KEY_ID
    app.config["SECRET_KEY_PREVIOUS_ID"] = os.environ.get(
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID", "").strip() \
        or store.DEFAULT_PREVIOUS_KEY_ID
    if not app.config["SECRET_KEY_PREVIOUS"] and \
            not store.valid_key_id_format(
                app.config["SECRET_KEY_PREVIOUS_ID"]):
        app.logger.warning(
            "DATAWATCH_SECRET_PREVIOUS_KEY_ID is not a "
            "valid key id; it labels nothing until a "
            "previous secret is configured, and startup "
            "will refuse then. Fix the label now.")
    # Fail closed on unusable key ids (track BN): an
    # invalid or duplicate label would silently break
    # token verification or rotation, so refuse to start
    # with a plain operator message instead of warning.
    app.config["SECRET_KEY_PREVIOUS_SINCE"] = os.environ.get(
        "DATAWATCH_SECRET_PREVIOUS_SINCE", "").strip()
    app.config["SECRET_KEY_PREVIOUS_OVERRIDE"] = \
        os.environ.get(
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
            "").strip() == "1"
    # Optional override expiry (track BP): past this date
    # the override stops holding the window open, at
    # startup and in the live verification check.
    app.config["SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"] = \
        os.environ.get(
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL",
            "").strip()
    config_error = store.key_config_error(
        app.config["SECRET_KEY_ID"],
        app.config["SECRET_KEY_PREVIOUS"],
        app.config["SECRET_KEY_PREVIOUS_ID"],
        current_secret=secret)
    if config_error:
        raise RuntimeError(
            "Refusing to start: " + config_error)
    # Previous-secret retirement guard (track BO): warn
    # past the seven-day window, refuse past fourteen
    # without the explicit override.
    corrected_since = ""
    if app.config["SECRET_KEY_PREVIOUS"]:
        # A recorded correction newer than the env date
        # is what startup judges (track BV), so fixing
        # the date on the ops page is enough to restart;
        # the mismatch warning stays until the env
        # variable matches.
        corrected_since = \
            store.corrected_previous_secret_since(
                db_path,
                app.config["SECRET_KEY_PREVIOUS"])
    guard_error, guard_warning = \
        store.previous_secret_guard(
            app.config["SECRET_KEY_PREVIOUS"],
            app.config["SECRET_KEY_PREVIOUS_SINCE"],
            override=app.config[
                "SECRET_KEY_PREVIOUS_OVERRIDE"],
            override_until=app.config[
                "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"],
            corrected_since=corrected_since)
    if guard_error:
        raise RuntimeError(
            "Refusing to start: " + guard_error)
    if guard_warning:
        app.logger.warning("%s", guard_warning)
    if not app.config["SECRET_KEY_PREVIOUS"] and (
            app.config["SECRET_KEY_PREVIOUS_SINCE"]
            or app.config["SECRET_KEY_PREVIOUS_OVERRIDE"]
            or app.config[
                "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"]):
        app.logger.warning(
            "DATAWATCH_SECRET_PREVIOUS_SINCE or "
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE is set "
            "without DATAWATCH_SECRET_PREVIOUS. Remove "
            "the leftover variables so the next rotation "
            "does not inherit a stale date or override.")
    if app.config["SECRET_KEY_PREVIOUS"] and \
            app.config["SECRET_KEY_PREVIOUS_OVERRIDE"]:
        app.logger.warning(
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE is on: "
            "the previous secret may stay past fourteen "
            "days. Remove the previous secret, its key "
            "id, its date, and the override together as "
            "soon as the window ends.")
    app.config["DB_PATH"] = db_path
    # Mail cap and circuit state persist in the app database by
    # default (track CI), no extra environment variable needed.
    mailer.set_db_path(db_path)
    if app.config["SECRET_KEY_PREVIOUS"]:
        # Record the first sighting at startup, not first
        # token use, so a dormant previous secret does not
        # get a fresh clock when first exercised (track BP
        # review). Best effort: verification fails closed
        # without a date if this cannot be recorded.
        try:
            store.record_previous_secret_sighting(
                db_path,
                app.config["SECRET_KEY_PREVIOUS"],
                app.config["SECRET_KEY_PREVIOUS_ID"])
        except sqlite3.Error:
            app.logger.warning(
                "previous secret sighting could not be "
                "recorded at startup")
    app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    # Static assets are referenced through versioned URLs (static_url),
    # so they can cache for a year; a changed file gets a new URL.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 31536000
    app.config.update(
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    _static_versions = {}

    def static_url(filename):
        """Versioned static URL: /static/style.css?v=<content hash>.

        Paired with the one-year SEND_FILE_MAX_AGE_DEFAULT, browsers
        cache assets across pages and deploys, and a changed file is
        picked up immediately because its URL changes. A content hash
        (not mtime) keeps the URL stable across container rebuilds
        that reset file timestamps.
        """
        version = _static_versions.get(filename)
        if version is None:
            try:
                with open(os.path.join(app.static_folder, filename),
                          "rb") as fh:
                    version = hashlib.sha256(fh.read()).hexdigest()[:12]
            except OSError:
                version = "0"
            _static_versions[filename] = version
        return url_for("static", filename=filename, v=version)

    @app.context_processor
    def _static_context():
        # Server-rendered so the print margin date works without
        # JavaScript. It changes once a day, so identical requests
        # on the same day still return identical bodies.
        today = datetime.datetime.now(datetime.timezone.utc)
        return {
            "static_url": static_url,
            "describe_cross_rule": engine.describe_cross_rule,
            "print_date": today.strftime("Printed %Y-%m-%d UTC"),
        }

    # Edge behavior first, so the HTTPS redirect runs before CSRF body
    # parsing and security headers wrap every response. See edge.py.
    edge.register_edge(app)

    @app.before_request
    def _remember_authenticated_request():
        g.authenticated_request = bool(session.get("user_id"))

    @app.after_request
    def _private_responses(response):
        if request.endpoint != "static" and (
            g.get("authenticated_request") or session.get("user_id")
            or request.path.startswith("/api/")
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    csrf = CSRFProtect(app)
    login_limiter = LoginRateLimiter()
    ip_login_limiter = LoginRateLimiter(limit=30)
    # Aggregate brake: pair/IP limits stop single-address attacks;
    # this high username-only ceiling only bites distributed
    # credential stuffing (100 failures/15min), where a temporary
    # lock is the lesser harm. Success resets pair and aggregate,
    # never the IP counter, so interleaved valid logins cannot
    # refill an attacker's IP budget.
    account_login_limiter = LoginRateLimiter(limit=100)
    app.register_blueprint(checker.bp)
    app.register_blueprint(recurring.bp)
    app.register_blueprint(pilot.bp)
    # The ingest API authenticates with API keys, not cookies, so CSRF
    # tokens do not apply there.
    csrf.exempt(recurring.api_bp)
    app.register_blueprint(recurring.api_bp)

    # Create tables on first request, not at import time, so importing the
    # app (e.g. during test collection) leaves no database file behind.
    @app.before_request
    def _ensure_db():
        if "new_share_url" in session:
            session.pop("new_share_url")
        if not app.config.get("_DB_READY"):
            store.init_db(db_path)
            # Deploy grace (track CE): password-check
            # reservations left by the previous process
            # settle free once instead of consuming the
            # interrupted-check allowance.
            store.settle_interrupted_reservations(
                db_path,
                started_before=app.config["_STARTED_AT"])
            app.config["_DB_READY"] = True

    # Drop the login if the account is gone or its password changed since
    # this session signed in. Runs before every other per-request hook.
    app.before_request(trust.validate_session(db_path))

    measurement_emit = _measurement_hooks(app)

    # Unread alert count for the nav bar, on every page when logged in.
    @app.before_request
    def _load_unread_alerts():
        g.unread_alerts = 0
        g.guard_notice = False
        if request.endpoint in ("static", "healthz", "favicon"):
            return
        if session.get("user_id"):
            try:
                g.unread_alerts = store.unread_alert_count(db_path, session["user_id"])
                g.guard_notice = store.guard_notice_pending(
                    db_path, session["user_id"]
                )
            except sqlite3.Error:
                g.unread_alerts = 0
                g.guard_notice = False

    @app.before_request
    def _beta_acceptance_gate():
        # Track DP: new accounts accept beta terms before
        # creating a dataset. Grandfathered accounts (no
        # required row) are never blocked.
        if request.method != "POST" or not session.get("user_id"):
            return None
        path = request.path
        # The synthetic sample dataset is exempt: it is the
        # safe file the pilot terms ask for.
        creating = path in (
            "/datasets/new",
            "/datasets/import-contract",
        ) or (path.startswith("/datasets/")
              and path.endswith(
                  ("/clone", "/run", "/fetch-now")))
        if not creating:
            return None
        try:
            user = store.get_user_by_id(
                db_path, session["user_id"]) or {}
            state = pilot.beta_acceptance_state(
                db_path, session["user_id"],
                session.get("username"),
                created_at=user.get("created_at"))
        except sqlite3.Error:
            return None
        if state["blocked"]:
            return redirect(
                "/beta-accept?next=/datasets/new")
        return None

    @app.route("/healthz")
    def healthz():
        # App up + SQLite readable. No login: the deploy health check and
        # the container HEALTHCHECK hit this. A DB failure is a 503.
        try:
            conn = dbconn.connect(db_path, rows=False, synchronous="FULL")
            try:
                conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name='users'"
                ).fetchone()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - health check must not raise
            return jsonify({"status": "error", "error": str(e)}), 503
        return jsonify({"status": "ok"})

    def _render_dashboard(
        error=None, status=200, search="", status_filter="all", tag_filter="",
        error_link=None, import_text="", import_filename="",
    ):
        if status_filter not in health.STATUS_FILTERS:
            status_filter = "all"
        search = (search or "").strip()[:120]
        # An unnormalizable tag filter matches nothing rather than
        # silently widening to every dataset: the sentinel can never
        # be a stored tag. The raw text is kept for display only.
        raw_tag = (tag_filter or "").strip()
        normalized_tag = store.normalize_tag(raw_tag)
        tag_filter = normalized_tag or ("\x00" if raw_tag else "")
        datasets = health.sort_health(
            store.dataset_health(db_path, session["user_id"])
        )
        # Search, status, and tag filtering run server-side over the
        # bounded health query (the account dataset quota caps rows).
        visible_datasets = health.filter_health(
            datasets, search, status_filter, tag_filter
        )
        all_tags = sorted(
            {tag for dataset in datasets for tag in dataset.get("tags", [])}
        )
        recent_runs = store.latest_runs(db_path, session["user_id"])
        alerts = store.list_alerts(db_path, session["user_id"], limit=50)
        recent_alerts = [a for a in alerts if not a["acknowledged"]][:5]
        sample_dataset = next(
            (dataset for dataset in datasets if dataset.get("is_sample")), None
        )
        sample_run = None
        if sample_dataset:
            sample_run = next(
                (
                    run
                    for run in recent_runs
                    if run["dataset_id"] == sample_dataset["id"]
                ),
                None,
            )
        return render_template(
            "dashboard.html",
            datasets=visible_datasets,
            total_datasets=len(datasets),
            search=search,
            status_filter=status_filter,
            tag_filter=normalized_tag or raw_tag[:40],
            all_tags=all_tags,
            filtering=bool(search) or status_filter != "all" or bool(raw_tag),
            recent_runs=recent_runs,
            unread_alerts=store.unread_alert_count(db_path, session["user_id"]),
            recent_alerts=recent_alerts,
            sample_dataset=sample_dataset,
            sample_run=sample_run,
            error_link=error_link,
            import_text=import_text,
            import_filename=import_filename,
            beta_state=_beta_state_with_dismiss(db_path),
            problem_count=health.problem_count(datasets),
            first_dataset=datasets[0] if datasets else None,
            import_token=_issue_create_token(),
            error=error,
        ), status

    def _beta_state_with_dismiss(db_path):
        state = pilot.beta_acceptance_state(
            db_path, session["user_id"],
            session.get("username"),
            created_at=(store.get_user_by_id(
                db_path, session["user_id"]) or {}
            ).get("created_at"))
        # Session-only dismiss: hides this reminder level for
        # this sign-in session; escalation or a new session
        # shows it again. Never permanent before the deadline,
        # and never hides the blocked notice past it.
        # Scoped to account + deadline + level, derived
        # server-side: a client cannot pre-dismiss a future
        # level, and switching accounts cannot suppress the
        # next account reminder. Logout clears the session.
        state["reminder_dismissed"] = bool(
            state.get("grandfathered")
            and not state.get("past_deadline")
            and session.get("beta_reminder_dismissed")
            == [session["user_id"], state.get("deadline"),
                state.get("reminder_level")])
        return state

    @app.post("/beta-reminder-dismiss")
    @login_required
    def beta_reminder_dismiss():
        state = pilot.beta_acceptance_state(
            app.config["DB_PATH"], session["user_id"],
            session.get("username"),
            created_at=(store.get_user_by_id(
                app.config["DB_PATH"], session["user_id"])
                or {}).get("created_at"))
        if state.get("grandfathered") \
                and not state.get("past_deadline"):
            session["beta_reminder_dismissed"] = [
                session["user_id"], state.get("deadline"),
                state.get("reminder_level")]
        return redirect("/")

    @app.route("/")
    def dashboard():
        if not session.get("user_id"):
            return checker.landing()
        return _render_dashboard(
            search=request.args.get("q", ""),
            status_filter=request.args.get("status", "all"),
            tag_filter=request.args.get("tag", ""),
        )

    @app.post("/datasets/sample")
    @login_required
    def dataset_sample():
        now = time.time()
        recent = [
            hit
            for hit in session.get("sample_creation_times", [])
            if isinstance(hit, (int, float)) and hit > now - 3600
        ]
        if (
            onboarding.find_sample_dataset(db_path, session["user_id"]) is None
            and len(recent) >= app.config.get("SAMPLE_CREATION_RATE_LIMIT", 5)
        ):
            return _render_dashboard(
                "The sample has been created several times this hour. "
                "Try again later, or start from a good file.",
                429,
            )
        try:
            dataset_id, run_id, created, result = onboarding.create_sample_dataset(
                db_path, session["user_id"]
            )
        except engine.ValidationBusy as exc:
            return _render_dashboard(str(exc), 429)
        except (ValueError, csv.Error) as exc:
            return _render_dashboard(str(exc), 400)
        if created:
            session["sample_creation_times"] = recent + [now]
        if created and result is not None:
            measurement_emit(
                "sample_dataset_created",
                events.result_properties(result),
                dataset_id=dataset_id,
            )
        if run_id is not None:
            return redirect(url_for("run_detail", run_id=run_id))
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    @app.post("/datasets/<int:dataset_id>/sample-delete")
    @login_required
    def dataset_sample_delete(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if (
            dataset is None
            or dataset["user_id"] != session["user_id"]
            or not onboarding.is_sample_dataset(dataset)
        ):
            abort(404)
        if not store.delete_dataset(db_path, dataset_id, session["user_id"]):
            abort(404)
        return redirect(url_for("dashboard"))


    @app.route("/datasets/<int:dataset_id>/contract.json")
    @login_required
    def dataset_contract_export(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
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

    @app.post("/datasets/import-contract")
    @login_required
    def dataset_contract_import():
        # Pasted JSON is handed back on every refusal or
        # conflict below, so recovery never means retyping
        # or re-pasting the contract (track BJ). File uploads
        # are not echoed into the textarea.
        pasted = request.form.get("contract_json", "")
        upload = request.files.get("contract_file")
        # Display name only: basename, bounded. The upload
        # itself is never kept, so every refusal below names
        # the file and asks for it again (track BN).
        import_filename = ""
        if upload is not None and upload.filename:
            import_filename = upload.filename.replace(
                "\\", "/").rsplit("/", 1)[-1]
            import_filename = "".join(
                c for c in import_filename
                if c.isprintable() and c not in
                "\u200b\u200c\u200d\u200e\u200f"
                "\u202a\u202b\u202c\u202d\u202e"
                "\u2066\u2067\u2068\u2069\ufeff").strip()
            if len(import_filename) > 120:
                import_filename = (
                    import_filename[:60] + "..."
                    + import_filename[-57:])
        if upload is not None and upload.filename:
            raw = upload.read(CONTRACT_IMPORT_MAX_BYTES + 1)
            if len(raw) > CONTRACT_IMPORT_MAX_BYTES:
                return _render_dashboard(
                    "Contract JSON is larger than the 1 MB limit.", 400,
                    import_filename=import_filename)
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                return _render_dashboard(
                    "Contract file is not UTF-8 text.", 400,
                    import_filename=import_filename)
        else:
            text = request.form.get("contract_json", "")
            if len(text.encode("utf-8", "ignore")) > CONTRACT_IMPORT_MAX_BYTES:
                return _render_dashboard(
                    "Contract JSON is larger than the 1 MB limit.", 400,
                    import_filename=import_filename)
        if not text.strip():
            return _render_dashboard(
                "Choose a contract JSON file or paste the JSON.", 400,
                import_filename=import_filename)
        contract, error = _parse_contract_import(text)
        if error:
            return _render_dashboard(
                f"Could not import contract: {error}", 400,
                import_text=pasted,
                import_filename=import_filename)
        token, refused, unverified = _resolve_create_token(
            request.form.get("create_token", ""))
        if refused:
            return _render_dashboard(
                "This account has submitted too many forms "
                "that could not be verified, so this import "
                "was not run and nothing was imported. Wait "
                "15 minutes, then reload this page and "
                "submit the import again.",
                429,
                import_text=pasted,
                import_filename=import_filename,
            )
        try:
            dataset_id, create_state = store.create_dataset_once(
                db_path, session["user_id"], contract["name"],
                contract, token, kind="import",
                secret=app.config["SECRET_KEY"],
                **_secret_ring_kwargs(),
            )
        except store.QuotaExceeded as exc:
            return _render_dashboard(
                str(exc), 400, import_text=pasted,
                import_filename=import_filename)
        if create_state == "mismatch":
            original = store.get_dataset(db_path, dataset_id)
            return _render_dashboard(
                "This import form was already submitted and "
                f"created \u201c{original['name']}\u201d. The "
                "contract in this retry is different, so "
                "nothing was imported. Open that dataset "
                f"from your dashboard (it is at "
                f"/datasets/{dataset_id}), or submit the "
                "import again to create a separate dataset; "
                "the first dataset stays as it is either way."
                + ("" if pasted.strip() else
                   " Choose the contract file again first: "
                   "uploads are not kept on this page."),
                409,
                error_link=(
                    url_for("dataset_detail",
                            dataset_id=dataset_id),
                    f"Open \u201c{original['name']}\u201d",
                ),
                import_text=pasted,
                import_filename=import_filename,
            )
        if create_state == "expired":
            return _render_dashboard(
                "This import form was already submitted more "
                "than seven days ago, so it cannot be reused. "
                "Nothing was imported. Check your dashboard "
                "for the dataset it created, or submit the "
                "import again to create a separate dataset.",
                409,
                import_text=pasted,
                import_filename=import_filename,
            )
        if create_state == "gone":
            return _render_dashboard(
                "This import form created a dataset earlier, "
                "but that dataset has since been deleted, so "
                "nothing was restored. Submit the import "
                "again to create a new dataset, or leave "
                "this page to cancel.",
                409,
                import_text=pasted,
                import_filename=import_filename,
            )
        if create_state == "replay":
            return redirect(url_for(
                "dataset_detail", dataset_id=dataset_id,
                notice="already-imported"))
        if unverified:
            return redirect(url_for(
                "dataset_detail", dataset_id=dataset_id,
                notice="unverified-form"))
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    signup_lock = threading.Lock()
    signup_gate = app.extensions["signup_gate"] = {"active": 0, "times": deque()}

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "GET":
            return render_template("auth.html", mode="register", error=None)
        raw_username = request.form.get("username", "")
        username = store.normalize_identity(raw_username) if len(raw_username) <= 256 else ""
        email, email_error = mailer.normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")
        if len(raw_username) > 256:
            error = "Username input can have up to 256 characters."
        elif not 3 <= len(username) <= 64:
            error = "Normalized username must be 3 to 64 characters."
        elif not auth.valid_new_password(password):
            error = auth.NEW_PASSWORD_ERROR
        elif email_error:
            error = email_error
        else:
            error = None
        if error:
            return render_template("auth.html", mode="register", error=error)
        now = time.time()
        recent = [hit for hit in session.get("signup_times", []) if hit > now - 3600]
        if len(recent) >= app.config.get("SIGNUP_RATE_LIMIT", 5):
            return render_template("auth.html", mode="register",
                                   error="Too many signup attempts this hour."), 429
        session["signup_times"] = recent + [now]
        with signup_lock:
            now = time.monotonic()
            times = signup_gate["times"]
            while times and times[0] <= now - 3600:
                times.popleft()
            if (len(times) >= app.config.get("SIGNUP_GLOBAL_HOURLY", 120)
                    or signup_gate["active"] >= app.config.get("SIGNUP_MAX_CONCURRENT", 2)):
                return render_template("auth.html", mode="register",
                                       error="Signup is busy. Try again later."), 429
            signup_gate["active"] += 1
            times.append(now)
        try:
            return _register_user(username, password, email)
        finally:
            with signup_lock:
                signup_gate["active"] -= 1

    def _register_user(username, password, email=None):
        error = None
        try:
            user_id = store.create_user(
                db_path, username, auth.hash_password(password), email=email
            )
            # Fresh cross-tab clear salt per sign-in
            # (track CM): never inherit a salt
            # planted before authentication.
            session.pop("carry_clear_salt", None)
            pilot.mark_beta_acceptance_required(
                db_path, user_id, username)
            if (request.form.get("accept_beta") == "1"
                    and request.form.get(
                        "accept_limits") == "1"):
                pilot.record_beta_acceptance(
                    db_path, user_id, pilot._ip_hash(),
                    username, method="registration")
            session["user_id"] = user_id
            session["username"] = username
            new_user = store.get_user_by_id(db_path, user_id)
            trust.stamp_session(new_user)
            # No-ops until a real mail transport is configured; the
            # address is stored unverified either way.
            trust.send_verification_email(db_path, new_user)
            attribution_at = session.get("measurement_template_at", 0)
            attribution_fresh = (
                isinstance(attribution_at, (int, float))
                and 0 <= time.time() - attribution_at <= 30 * 86400
            )
            measurement_emit(
                "signup_completed",
                {
                    "signup_source": "checker_save"
                    if session.get("pending_contract_token")
                    else session.get("measurement_signup_source", "direct")
                    if attribution_fresh
                    else "direct",
                    "template_slug": session.get("measurement_template_slug")
                    if attribution_fresh
                    or session.get("pending_contract_token")
                    else None,
                },
                user_id=user_id,
            )
            if pilot.beta_acceptance_state(
                    db_path, user_id, username)["blocked"]:
                return redirect("/beta-accept?next=/")
            pending = checker.claim_pending_contract(db_path, user_id)
            return redirect(pending or url_for("dashboard"))
        except ValueError as e:
            error = str(e)
        return render_template("auth.html", mode="register", error=error)

    def _safe_next(value):
        # Local paths only, validated after decoding so encoded
        # slashes and control characters cannot smuggle a host.
        if not value or len(value) > 512:
            return None
        decoded = urllib.parse.unquote(value)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
            return None
        if "\\" in decoded or not decoded.startswith("/"):
            return None
        if decoded.startswith("//") or decoded.startswith("/\\"):
            return None
        parts = urllib.parse.urlsplit(decoded)
        if parts.scheme or parts.netloc:
            return None
        if parts.path in ("/logout", "/login", "/register"):
            return None
        return value

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            username = store.normalize_identity(request.form.get("username", ""))
            password = request.form.get("password", "")
            # Layered throttle: failures lock the (username, client
            # IP) pair at 5 and the client IP alone at 30, both per
            # 15 minutes. Keying the account lock to the pair means
            # an attacker cannot lock a victim out from another
            # address, and the per-IP cap still stops one address
            # spraying many usernames. The 429 wording is identical
            # for unknown usernames, so neither layer enumerates.
            ip_key = hashlib.sha256(
                ("ip:" + edge.client_ip()).encode("utf-8")).digest()
            limiter_key = hashlib.sha256(
                (username + "\x00").encode("utf-8") + ip_key).digest()
            account_key = hashlib.sha256(
                ("account:" + username).encode("utf-8")).digest()
            if (login_limiter.is_locked(limiter_key)
                    or ip_login_limiter.is_locked(ip_key)
                    or account_login_limiter.is_locked(account_key)):
                app.logger.info("event=login_rate_limited")
                return render_template(
                    "auth.html",
                    mode="login",
                    username=username,
                    error="Too many failed login attempts. Try again in 15 minutes.",
                ), 429
            user = store.get_user(db_path, username)
            if user is None:
                # Same PBKDF2 work as a wrong password, so timing
                # does not reveal which usernames exist.
                auth.verify_dummy(password)
                password_ok = False
            else:
                password_ok = auth.verify_password(
                    password, user["password_hash"]
                )
            if not password_ok:
                login_limiter.record_failure(limiter_key)
                ip_login_limiter.record_failure(ip_key)
                account_login_limiter.record_failure(account_key)
                app.logger.info("event=login_failed")
                error = "Wrong username or password."
            else:
                if auth.needs_rehash(user["password_hash"]):
                    store.update_password_hash(
                        db_path, user["id"], auth.hash_password(password)
                    )
                login_limiter.reset(limiter_key)
                account_login_limiter.reset(account_key)
                app.logger.info("event=login_success")
                # Fresh cross-tab clear salt per sign-in
                # (track CM): never inherit a salt
                # planted before authentication.
                session.pop("carry_clear_salt", None)
                session["user_id"] = user["id"]
                session["username"] = user["username"]
                trust.stamp_session(user)
                if pilot.beta_acceptance_state(
                        db_path, user["id"],
                        user["username"])["blocked"]:
                    return redirect("/beta-accept?next=/")
                pending = checker.claim_pending_contract(db_path, user["id"])
                return redirect(
                    pending or _safe_next(request.args.get("next"))
                    or url_for("dashboard"))
        notice = None
        if request.method == "GET" and \
                session.pop("session_invalidated", None):
            notice = (
                "You were signed out because your password "
                "was changed or your session ended. Sign in "
                "again; any builder draft in this browser "
                "will be offered back.")
        return render_template(
            "auth.html", mode="login", error=error,
            notice=notice,
            username=(store.normalize_identity(
                request.form.get("username", ""))
                if request.method == "POST" else ""))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    def _template_draft(slug, variant="full"):
        tpl = checker.TEMPLATES.get(slug)
        if tpl is None:
            return None
        required = checker.template_required_columns(slug) or []
        return {
            "slug": slug,
            "name": tpl["name"],
            "vendor": tpl["vendor"],
            "source": tpl["source"],
            "summary": tpl["summary"],
            "columns": len(tpl["columns"]),
            "required_columns": len(required),
            "variant": variant,
            "variant_columns": (
                len(required) if variant == "required" else len(tpl["columns"])
            ),
            "has_custom_checks": bool(tpl.get("checks")),
        }

    def _example_draft(slug):
        ex = checker.EXAMPLES.get(slug)
        if ex is None:
            return None
        return {
            "slug": slug,
            "name": ex["name"],
            "summary": ex["summary"],
            "columns": len(ex["columns"]),
        }

    def _builder_error_target(error, prefill):
        """Field id an error-summary link should jump to.

        Keyboard users land on the summary after a failed save;
        the link must take them to the field that needs fixing,
        not leave them tabbing through the whole builder.
        """
        if not error:
            return None
        names = [str(col.get("name") or "")
                 for col in (prefill or [])]
        match = re.search(r"Column '([^']+)' is listed twice",
                          error)
        if match:
            hits = [i for i, name in enumerate(names)
                    if name == match.group(1)]
            if len(hits) > 1:
                return f"col-name-{hits[1] + 1}"
            if hits:
                return f"col-name-{hits[0] + 1}"
        match = re.match(r"([^:]{1,80}): ", error)
        if match and match.group(1) in names:
            return f"col-name-{names.index(match.group(1)) + 1}"
        if "at least one column" in error:
            return "add-col"
        if "template" in error.lower():
            return "template_pick"
        if "example" in error.lower():
            return "example_pick"
        if "Upload one" in error or "inferred a lot" in error:
            return "inference_file"
        if "name" in error.lower():
            return "dataset_name"
        # Unmapped errors get no field link: a confident link
        # to the wrong field is worse than none.
        return None

    def _token_epoch():
        # Folding the session version in means a password
        # change, which bumps it, invalidates every unclaimed
        # token issued before the change.
        return (
            f"{session.get('session_epoch', '')}:"
            f"{session.get('session_version', 0)}"
        )

    def _secret_ring_kwargs():
        # Live cutoff (track BP): past fourteen days the
        # previous secret stops verifying in this running
        # process too, not only at the next restart.
        return {
            "previous_secret":
                store.previous_secret_for_verification(
                    app.config["DB_PATH"],
                    app.config.get(
                        "SECRET_KEY_PREVIOUS", ""),
                    app.config.get(
                        "SECRET_KEY_PREVIOUS_SINCE", ""),
                    override=app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE",
                        False),
                    override_until=app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE_"
                        "UNTIL", ""),
                    previous_key_id=app.config.get(
                        "SECRET_KEY_PREVIOUS_ID",
                        store.DEFAULT_PREVIOUS_KEY_ID)),
            "key_id": app.config.get(
                "SECRET_KEY_ID", store.DEFAULT_KEY_ID),
            "previous_key_id": app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
        }

    def _issue_create_token():
        return store.issue_create_token(
            app.config["SECRET_KEY"], session["user_id"],
            epoch=_token_epoch(),
            key_id=app.config.get(
                "SECRET_KEY_ID", store.DEFAULT_KEY_ID))

    def _valid_create_token(token):
        return store.valid_create_token(
            app.config["SECRET_KEY"], session["user_id"], token,
            epoch=_token_epoch(), **_secret_ring_kwargs())

    def _stale_legit_create_token(raw):
        """True when the token was genuinely issued to this
        account but under an older password generation (or
        before epoch binding existed). Such a stale tab is
        legitimate use, not an attack: it creates without
        duplicate protection and never counts toward the
        invalid-token limit."""
        secret = app.config["SECRET_KEY"]
        user_id = session["user_id"]
        if store.valid_create_token(
                secret, user_id, raw,
                **_secret_ring_kwargs()):
            return True
        epoch = session.get("session_epoch", "")
        current = session.get("session_version", 0)
        if not isinstance(current, int):
            return False
        for version in range(current - 1,
                             max(-1, current - 11), -1):
            if store.valid_create_token(
                    secret, user_id, raw,
                    epoch=f"{epoch}:{version}",
                    **_secret_ring_kwargs()):
                return True
        return False

    def _resolve_create_token(raw):
        """(token, refused, unverified) for a submitted token.

        A missing token keeps the old fail-open behavior for
        cached forms. A valid token passes. A token that
        already created a dataset still passes, so replays
        survive a password change. A genuinely issued but
        stale token creates without protection and is flagged
        unverified so the landing page can say the form was
        out of date. Anything else present but invalid or
        unsigned is logged without its value and counted per
        account; past the limit the caller refuses plainly
        instead of creating."""
        if not raw:
            return "", False, False
        valid = _valid_create_token(raw)
        if valid:
            return valid, False, False
        if store.create_token_claimed(
                db_path, session["user_id"], raw):
            return raw, False, False
        if _stale_legit_create_token(raw):
            app.logger.info(
                "event=stale_epoch_create_token user_id=%s",
                session["user_id"])
            return "", False, True
        count = store.record_invalid_create_token(
            db_path, session["user_id"])
        app.logger.warning(
            "event=invalid_create_token user_id=%s count=%s",
            session["user_id"], count)
        return "", count > store.INVALID_CREATE_TOKEN_LIMIT, True

    def _render_dataset_new(
        error=None,
        prefill=None,
        prefill_rules=None,
        prefill_lists=None,
        dataset_name="orders",
        draft=None,
        contract_origin="manual",
        inference_name="",
        inference_text="",
        template_slug="",
        template_variant="full",
        example_slug="",
        status=200,
        error_link=None,
        create_token=None,
    ):
        if template_variant not in checker.TEMPLATE_VARIANTS:
            template_variant = "full"
        columns = prefill or ORDERS_CONTRACT["columns"]
        return render_template(
            "dataset_new.html",
            error=error,
            error_link=error_link,
            error_target=_builder_error_target(error, columns),
            prefill=columns,
            prefill_rules=_rule_rows(prefill_rules),
            prefill_lists=_list_rows(prefill_lists),
            dataset_name=dataset_name,
            draft=draft,
            contract_origin=contract_origin,
            inference_name=inference_name,
            inference_text=inference_text,
            templates=checker.TEMPLATES,
            template_slug=template_slug,
            template_variant=template_variant,
            template_draft=_template_draft(template_slug, template_variant),
            examples=checker.EXAMPLES,
            example_slug=example_slug,
            example_draft=_example_draft(example_slug),
            create_token=create_token or _issue_create_token(),
        ), status

    @app.post("/datasets/new/infer")
    @login_required
    def dataset_infer():
        inference_name = request.form.get("inference_name", "").strip()
        inference_text = request.form.get("inference_text", "")
        uploaded = request.files.get("inference_file")
        has_upload = bool(uploaded and uploaded.filename)
        has_paste = bool(inference_text.strip())
        preserved_text = (
            inference_text if len(inference_text) <= 20_000 else ""
        )
        if has_upload == has_paste:
            return _render_dataset_new(
                error="Upload one CSV, XLSX, JSON, or NDJSON file, or paste CSV or JSON text.",
                inference_name=inference_name[:engine.MAX_NAME],
                inference_text=preserved_text,
                status=400,
            )
        if (
            len(store.list_datasets(db_path, session["user_id"]))
            >= store.MAX_DATASETS_PER_ACCOUNT
        ):
            return _render_dataset_new(
                error=(
                    "Dataset limit reached "
                    f"({store.MAX_DATASETS_PER_ACCOUNT} per account during "
                    "beta). Delete a dataset you no longer need, then try "
                    "again."
                ),
                inference_name=inference_name[:engine.MAX_NAME],
                inference_text=preserved_text,
                status=400,
            )
        now = time.time()
        recent = [
            hit
            for hit in session.get("inference_times", [])
            if isinstance(hit, (int, float)) and hit > now - 3600
        ]
        if len(recent) >= app.config.get("INFERENCE_RATE_LIMIT", 20):
            return _render_dataset_new(
                error=(
                    "You have inferred a lot of drafts this hour. "
                    "Wait a while, then try again."
                ),
                inference_name=inference_name[:engine.MAX_NAME],
                inference_text=preserved_text,
                status=429,
            )
        session["inference_times"] = recent + [now]
        try:
            if has_upload:
                contract, draft = onboarding.infer_from_upload(
                    uploaded.filename,
                    uploaded.read(),
                    inference_name or None,
                )
            else:
                contract, draft = onboarding.infer_from_paste(
                    inference_text,
                    inference_name or None,
                )
        except engine.ValidationBusy as exc:
            return _render_dataset_new(
                error=str(exc),
                inference_name=inference_name[:engine.MAX_NAME],
                inference_text=preserved_text,
                status=429,
            )
        except (ValueError, csv.Error) as exc:
            return _render_dataset_new(
                error=str(exc),
                inference_name=inference_name[:engine.MAX_NAME],
                inference_text=preserved_text,
                status=400,
            )
        measurement_emit(
            "contract_draft_inferred",
            {
                "file_type": draft["file_type"],
                "row_bucket": events.rows_bucket(draft["rows"]),
                "column_count_bucket": events.columns_bucket(
                    draft["columns"]
                ),
            },
        )
        return _render_dataset_new(
            prefill=contract["columns"],
            dataset_name=contract["name"],
            draft=draft,
            contract_origin="inferred",
        )

    @app.route("/datasets/new", methods=["GET", "POST"])
    @login_required
    def dataset_new():
        if request.method == "GET":
            example_slug = request.args.get("example", "")
            if example_slug:
                contract = checker.example_contract(example_slug)
                if contract is None:
                    return _render_dataset_new(
                        error="That example does not exist. Pick one from the list.",
                        status=400,
                    )
                if (
                    len(store.list_datasets(db_path, session["user_id"]))
                    >= store.MAX_DATASETS_PER_ACCOUNT
                ):
                    return _render_dataset_new(
                        error=(
                            "Dataset limit reached "
                            f"({store.MAX_DATASETS_PER_ACCOUNT} per account during "
                            "beta). Delete a dataset you no longer need, then try "
                            "again."
                        ),
                        status=400,
                    )
                return _render_dataset_new(
                    prefill=contract["columns"],
                    prefill_rules=contract.get("cross_rules"),
                    dataset_name=contract["name"],
                    contract_origin="example",
                    example_slug=example_slug,
                )
            slug = request.args.get("template", "")
            if not slug:
                return _render_dataset_new()
            variant = request.args.get("variant", "full")
            if variant not in checker.TEMPLATE_VARIANTS:
                return _render_dataset_new(
                    error="Pick the full template or required columns only.",
                    status=400,
                )
            contract = checker.template_contract(slug, variant)
            if contract is None:
                if slug in checker.TEMPLATES:
                    # Required-only asked for a template whose vendor
                    # requires no single column (Klaviyo).
                    return _render_dataset_new(
                        error=(
                            "That template has no required-only contract: "
                            "the vendor requires no single column. Use the "
                            "full template and remove columns you do not "
                            "receive."
                        ),
                        status=400,
                    )
                return _render_dataset_new(
                    error="That template does not exist. Pick one from the list.",
                    status=400,
                )
            if (
                len(store.list_datasets(db_path, session["user_id"]))
                >= store.MAX_DATASETS_PER_ACCOUNT
            ):
                return _render_dataset_new(
                    error=(
                        "Dataset limit reached "
                        f"({store.MAX_DATASETS_PER_ACCOUNT} per account during "
                        "beta). Delete a dataset you no longer need, then try "
                        "again."
                    ),
                    status=400,
                )
            return _render_dataset_new(
                prefill=contract["columns"],
                dataset_name=contract["name"],
                contract_origin="template",
                template_slug=slug,
                template_variant=variant,
            )

        template_slug = request.form.get("template_slug", "")
        template_variant = request.form.get("template_variant", "full")
        example_slug = request.form.get("example_slug", "")
        if template_variant not in checker.TEMPLATE_VARIANTS:
            template_variant = "full"
        if (
            request.form.get("contract_origin") == "template"
            and template_slug in checker.TEMPLATES
        ):
            contract_origin = "template"
            example_slug = ""
        elif (
            request.form.get("contract_origin") == "example"
            and example_slug in checker.EXAMPLES
        ):
            contract_origin = "example"
            template_slug = ""
            template_variant = "full"
        elif request.form.get("contract_origin") == "inferred":
            contract_origin = "inferred"
            template_slug = ""
            template_variant = "full"
            example_slug = ""
        else:
            contract_origin = "manual"
            template_slug = ""
            template_variant = "full"
            example_slug = ""
        contract, error = _parse_contract_form(request.form)
        dataset_name = (
            request.form.get("dataset_name", "").strip()[:engine.MAX_NAME]
            or "orders"
        )
        if error:
            return _render_dataset_new(
                error=error,
                prefill=_builder_prefill(request.form),
                prefill_rules=_builder_rule_prefill(request.form),
                prefill_lists=_builder_list_prefill(request.form),
                dataset_name=dataset_name,
                contract_origin=contract_origin,
                template_slug=template_slug,
                template_variant=template_variant,
                example_slug=example_slug,
                create_token=request.form.get("create_token") or None,
            )

        if not contract["columns"]:
            return _render_dataset_new(
                error="A dataset needs at least one column.",
                prefill=_builder_prefill(request.form),
                prefill_rules=_builder_rule_prefill(request.form),
                prefill_lists=_builder_list_prefill(request.form),
                dataset_name=dataset_name,
                contract_origin=contract_origin,
                template_slug=template_slug,
                template_variant=template_variant,
                example_slug=example_slug,
                create_token=request.form.get("create_token") or None,
            )

        token, refused, unverified = _resolve_create_token(
            request.form.get("create_token", ""))
        if refused:
            return _render_dataset_new(
                error=(
                    "This account has submitted too many "
                    "forms that could not be verified, so "
                    "this dataset was not created. Your "
                    "entries are kept below. Wait 15 "
                    "minutes, then submit this form again."
                ),
                prefill=_builder_prefill(request.form),
                prefill_rules=_builder_rule_prefill(request.form),
                prefill_lists=_builder_list_prefill(request.form),
                dataset_name=dataset_name,
                contract_origin=contract_origin,
                template_slug=template_slug,
                template_variant=template_variant,
                example_slug=example_slug,
                status=429,
            )
        try:
            dataset_id, create_state = store.create_dataset_once(
                db_path, session["user_id"], contract["name"],
                contract, token,
                secret=app.config["SECRET_KEY"],
                **_secret_ring_kwargs(),
            )
        except store.QuotaExceeded as exc:
            return _render_dataset_new(
                error=str(exc),
                prefill=contract["columns"],
                prefill_rules=contract.get("cross_rules"),
                prefill_lists=contract.get("expected_lists"),
                dataset_name=contract["name"],
                contract_origin=contract_origin,
                template_slug=template_slug,
                template_variant=template_variant,
                example_slug=example_slug,
                create_token=request.form.get("create_token") or None,
                status=400,
            )
        if create_state in ("mismatch", "gone", "expired"):
            # Edited retry or deleted original: nothing was
            # created or changed. Show the edited values back
            # with a fresh token so creating a separate
            # dataset is an explicit submit, never automatic.
            if create_state == "mismatch":
                original = store.get_dataset(db_path, dataset_id)
                error = (
                    "This form was already submitted and "
                    f"created \u201c{original['name']}\u201d. "
                    "The changes in this retry were not saved. "
                    "Open that dataset from your dashboard, or "
                    "submit this form again to create a "
                    "separate dataset with the values below."
                )
            elif create_state == "expired":
                error = (
                    "This form was already submitted more "
                    "than seven days ago, so it cannot be "
                    "reused. Nothing was created. Check your "
                    "dashboard for the dataset it created, or "
                    "submit this form again to create a "
                    "separate dataset with the values below."
                )
            else:
                error = (
                    "This form created a dataset earlier, but "
                    "that dataset has since been deleted, so "
                    "nothing was restored. Submit this form "
                    "again to create a new dataset with the "
                    "values below, or leave this page to "
                    "cancel."
                )
            error_link = None
            if create_state == "mismatch":
                original = store.get_dataset(db_path, dataset_id)
                if original is not None:
                    error_link = (
                        url_for("dataset_detail",
                                dataset_id=dataset_id),
                        f"Open \u201c{original['name']}\u201d",
                    )
            return _render_dataset_new(
                error=error,
                error_link=error_link,
                prefill=_builder_prefill(request.form),
                prefill_rules=_builder_rule_prefill(request.form),
                prefill_lists=_builder_list_prefill(request.form),
                dataset_name=dataset_name,
                contract_origin=contract_origin,
                template_slug=template_slug,
                template_variant=template_variant,
                example_slug=example_slug,
                status=409,
            )
        session["builder_saved_draft"] = (
            "datawatch-builder-draft:"
            + session["username"] + ":/datasets/new")
        if create_state == "replay":
            return redirect(url_for(
                "dataset_detail", dataset_id=dataset_id,
                notice="already-created"))
        if unverified:
            return redirect(url_for(
                "dataset_detail", dataset_id=dataset_id,
                notice="unverified-form"))
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id))

    def _render_dataset(dataset, error=None, alert_prefill=None,
                        notice=None, error_link=None):
        try:
            engine.validate_contract(dataset["contract"])
        except ValueError as exc:
            error = error or (
                "This legacy contract exceeds current limits and cannot run. "
                f"Edit it to replace the contract. {exc}"
            )
            dataset = dict(dataset)
            columns = dataset["contract"].get("columns", [])
            dataset["contract"] = {"columns": [
                {
                    **column,
                    "name": engine.shorten(str(column.get("name", "")), engine.MAX_COLUMN_NAME),
                    "pattern": engine.shorten(column.get("pattern"), 500),
                    "allowed": [
                        engine.shorten(str(value), engine.MAX_ALLOWED_VALUE)
                        for value in (column.get("allowed") or [])[:engine.MAX_ALLOWED]
                    ] or None,
                }
                for column in columns[:engine.MAX_COLUMNS]
                if isinstance(column, dict)
            ]}
        runs = store.list_runs(db_path, dataset["id"])
        trend_svg = charts.score_trend_svg(list(reversed(runs))) if runs else ""
        # Threshold suggestions come from the dataset's own deliveries;
        # the sample dataset never gets one. Applying a suggestion only
        # prefills the form (alert_prefill); saving stays the owner's
        # explicit submit.
        suggestion = None
        if not dataset.get("is_sample"):
            suggestion = suggestions.threshold_suggestions(
                store.recent_deliveries(
                    db_path, dataset["id"], limit=suggestions.WINDOW
                )
            )
        alert_rules = store.get_alert_rules(db_path, dataset["id"])
        if alert_prefill is not None:
            alert_rules = alert_prefill
        ack_list = (
            store.list_warning_acknowledgements(
                db_path, dataset["id"], dataset["user_id"]
            )
            or []
        )
        active_acks = [a for a in ack_list if a["active"]]
        ack_cap = {
            "owner_cap": dataset.get("ack_aggregate_cap"),
            "effective_cap": store.ack_aggregate_cap_for(
                dataset.get("ack_aggregate_cap"), active_acks
            ),
            "active_count": len(active_acks),
            "ceiling_exposure": sum(
                a["ceiling"] for a in active_acks
                if a.get("ceiling") is not None
            ),
            "unlimited_count": sum(
                1 for a in active_acks if a.get("ceiling") is None
            ),
            "observed_total": sum(
                a["observed_count"] or 0 for a in active_acks
            ),
            "owner_deviation_cap": dataset.get(
                "ack_aggregate_deviation_cap"
            ),
            "effective_deviation_cap": (
                store._decimal_text(
                    store.ack_aggregate_deviation_cap_for(
                        dataset.get(
                            "ack_aggregate_deviation_cap"
                        ),
                        active_acks,
                    )
                )
                if store.ack_aggregate_deviation_cap_for(
                    dataset.get("ack_aggregate_deviation_cap"),
                    active_acks,
                ) is not None else None
            ),
        }
        return render_template(
            "dataset.html",
            dataset=dataset,
            runs=runs,
            trend_svg=trend_svg,
            schedule=store.get_schedule(db_path, dataset["id"]),
            alert_rules=alert_rules,
            suggestion=suggestion,
            versions=store.list_contract_versions(
                db_path, dataset["id"], dataset["user_id"], limit=100
            ),
            warning_suggestions=store.warning_allowed_suggestions(
                db_path, dataset["id"], dataset["contract"]
            ),
            warning_groups=store.latest_warning_groups(
                db_path, dataset["id"]
            ),
            group_renames=store.group_rename_suggestions(
                db_path, dataset["id"], dataset["contract"],
                dataset.get("current_contract_version_id"),
            ),
            group_rename_transitions=(
                store.list_group_rename_transitions(
                    db_path, dataset["id"]
                )
            ),
            warning_acknowledgements=(
                ack_list
            ),
            ack_cap=ack_cap,
            ack_cadence=store.ack_cadence_windows(
                db_path, dataset["id"]
            ),
            refill_queue=store.ack_refill_queue(
                ack_list,
                store.ack_refill_slot_times(
                    db_path, dataset["id"]),
            ),
            tags=store.list_dataset_tags(db_path, dataset["id"]),
            max_tags=store.MAX_TAGS_PER_DATASET,
            clone_token=_issue_create_token(),
            error=error,
            error_link=error_link,
            notice=notice,
        )

    @app.route("/datasets/<int:dataset_id>")
    @login_required
    def dataset_detail(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        alert_prefill = None
        if request.args.get("suggest") == "1" and not dataset.get("is_sample"):
            suggestion = suggestions.threshold_suggestions(
                store.recent_deliveries(
                    db_path, dataset_id, limit=suggestions.WINDOW
                )
            )
            if suggestion["enough"]:
                alert_prefill = {
                    "score_below": suggestion["score_below"],
                    "errors_above": suggestion["errors_above"],
                }
        notice = None
        replay_verbs = {
            "already-created": "Already saved",
            "already-imported": "Already imported",
            "already-cloned": "Already cloned",
        }
        replay_verb = replay_verbs.get(request.args.get("notice"))
        if replay_verb:
            notice = (
                f"{replay_verb}. Your earlier submit created "
                f"\u201c{dataset['name']}\u201d, so no duplicate "
                "was made and you are viewing that saved "
                "dataset. Any changes typed after that first "
                "save were not applied. Need a separate copy? "
                "Clone this dataset below or start a new one "
                "from the dashboard."
            )
        if request.args.get("notice") == "unverified-form":
            notice = (
                "Saved. The form you submitted was out of "
                "date, so it could not be checked for a "
                "duplicate submit. If you meant to retry an "
                "earlier save, check your dashboard for a "
                "copy before creating another. Reloading "
                "the form before the next create avoids "
                "this."
            )
        if request.args.get("notice") == "unchanged":
            notice = (
                "Nothing changed: the contract checks exactly "
                "what the current version checks, so no new "
                "version was saved and explicit defaults were "
                "not pinned. This save does not reactivate "
                "warning acknowledgements."
            )
        return _render_dataset(
            dataset, alert_prefill=alert_prefill, notice=notice
        )

    @app.post("/datasets/<int:dataset_id>/tags")
    @login_required
    def dataset_tags_add(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        raw = request.form.get("tags", "")
        _tags, error = store.add_dataset_tags(
            db_path, dataset_id, session["user_id"], raw.split(",")
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(url_for("dataset_detail", dataset_id=dataset_id) + "#tags")

    @app.post("/datasets/<int:dataset_id>/tags/remove")
    @login_required
    def dataset_tags_remove(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        store.remove_dataset_tag(
            db_path, dataset_id, session["user_id"], request.form.get("tag", "")
        )
        return redirect(url_for("dataset_detail", dataset_id=dataset_id) + "#tags")

    @app.route("/datasets/<int:dataset_id>/run", methods=["POST"])
    @login_required
    def dataset_run(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)

        text = None
        xlsx_bytes = None
        json_bytes = None
        filename = None
        source_encoding = None

        sample = request.form.get("sample")
        if sample in ("clean", "dirty"):
            sample_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "data",
                f"sample_orders_{sample}.csv",
            )
            with open(sample_path, encoding="utf-8") as f:
                text = f.read()
            filename = os.path.basename(sample_path)
        elif request.files.get("csv_file") and request.files["csv_file"].filename:
            uploaded = request.files["csv_file"]
            data = uploaded.read()
            filename = uploaded.filename
            # Content decides; a .xlsx/.json name whose content is not
            # that format is refused instead of being decoded as
            # mangled CSV text.
            if engine.is_xlsx_bytes(data):
                xlsx_bytes = data
            elif filename.lower().endswith(".xlsx"):
                return _render_dataset(
                    dataset, "That file is not a valid XLSX workbook."
                )
            elif filename.lower().endswith(".csv"):
                try:
                    text, source_encoding = engine.decode_text_bytes(data)
                except ValueError as exc:
                    return _render_dataset(dataset, str(exc))
            elif engine.sniff_json_kind(data) is not None:
                json_bytes = data
            elif filename.lower().endswith((".json", ".ndjson")):
                return _render_dataset(
                    dataset,
                    "That file is not valid JSON. Upload a JSON array "
                    "of objects or NDJSON (one object per line).",
                )
            else:
                try:
                    text, source_encoding = engine.decode_text_bytes(data)
                except ValueError as exc:
                    return _render_dataset(dataset, str(exc))
        elif request.form.get("csv_text"):
            pasted = request.form["csv_text"]
            if engine.sniff_json_kind(pasted.encode("utf-8")) is not None:
                json_bytes = pasted.encode("utf-8")
                filename = "pasted.json"
            else:
                text = pasted
                filename = "pasted.csv"

        if text is None and xlsx_bytes is None and json_bytes is None:
            return _render_dataset(
                dataset,
                "Upload a CSV, XLSX, JSON, or NDJSON file, paste CSV "
                "or JSON text, or use a sample.",
            )

        try:
            run_id, _result = monitor.execute_run(
                db_path, dataset, text, filename, require_data_rows=True,
                xlsx_bytes=xlsx_bytes, json_bytes=json_bytes,
                source_encoding=source_encoding,
            )
        except engine.ValidationBusy as exc:
            return _render_dataset(dataset, str(exc)), 429
        except (ValueError, csv.Error) as exc:
            return _render_dataset(dataset, str(exc))
        return redirect(url_for("run_detail", run_id=run_id))

    VALID_INTERVALS = (15, 60, 360, 1440)

    @app.route("/datasets/<int:dataset_id>/schedule", methods=["POST"])
    @login_required
    def dataset_schedule(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        try:
            interval = int(request.form.get("interval_minutes", "").strip())
        except ValueError:
            interval = None
        if interval not in VALID_INTERVALS:
            return _render_dataset(dataset, "Pick a valid interval.")
        enabled = request.form.get("enabled") == "on"
        store.upsert_schedule(db_path, dataset_id, interval, enabled)
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    @app.route("/datasets/<int:dataset_id>/run-now", methods=["POST"])
    @login_required
    def dataset_run_now(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        stored = store.get_last_csv(db_path, dataset_id)
        if stored is None:
            return _render_dataset(
                dataset,
                "Upload or run a file first — there is nothing to re-check yet.",
            )
        try:
            run_id, _result = monitor.execute_run(
                db_path, dataset, stored["text"], stored["filename"],
                source="scheduled",
            )
        except engine.ValidationBusy as exc:
            return _render_dataset(dataset, str(exc)), 429
        except (ValueError, csv.Error) as e:
            return _render_dataset(dataset, str(e))
        return redirect(url_for("run_detail", run_id=run_id))

    @app.route("/datasets/<int:dataset_id>/alert-rules", methods=["POST"])
    @login_required
    def dataset_alert_rules(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        score_raw = (request.form.get("score_below") or "").strip()
        errors_raw = (request.form.get("errors_above") or "").strip()
        warnings_raw = (request.form.get("warnings_above") or "").strip()

        score_below = None
        if score_raw:
            try:
                score_below = float(score_raw)
            except ValueError:
                score_below = None
                return _render_dataset(
                    dataset, "Score threshold must be a number between 0 and 100."
                )
            if not 0 <= score_below <= 100:
                return _render_dataset(
                    dataset, "Score threshold must be a number between 0 and 100."
                )

        errors_above = None
        if errors_raw:
            try:
                errors_above = int(errors_raw)
            except ValueError:
                return _render_dataset(
                    dataset,
                    "Error threshold must be a whole number of 0 or more.",
                )
            if errors_above < 0:
                return _render_dataset(
                    dataset,
                    "Error threshold must be a whole number of 0 or more.",
                )

        warnings_above = None
        if warnings_raw:
            try:
                warnings_above = int(warnings_raw)
            except ValueError:
                return _render_dataset(
                    dataset,
                    "Warning threshold must be a whole number of 0 or more.",
                )
            if warnings_above < 0:
                return _render_dataset(
                    dataset,
                    "Warning threshold must be a whole number of 0 or more.",
                )

        store.set_alert_rules(
            db_path, dataset_id, score_below, errors_above, warnings_above
        )
        return redirect(url_for("dataset_detail", dataset_id=dataset_id))

    @app.route("/datasets/<int:dataset_id>/allowed-values", methods=["POST"])
    @login_required
    def dataset_add_allowed_value(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        try:
            run_id = int(request.form.get("run_id", ""))
        except ValueError:
            run_id = None
        _version, error = store.add_allowed_value(
            db_path,
            dataset_id,
            session["user_id"],
            request.form.get("column", ""),
            request.form.get("value", ""),
            run_id=run_id,
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id) + "#warning-values"
        )

    @app.route(
        "/datasets/<int:dataset_id>/group-renames", methods=["POST"]
    )
    @login_required
    def dataset_accept_group_rename(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        try:
            run_id = int(request.form.get("run_id", ""))
        except ValueError:
            run_id = None
        try:
            rule_index = int(request.form.get("rule_index", ""))
        except ValueError:
            rule_index = -1
        try:
            contract_version_id = int(
                request.form.get("contract_version_id", "")
            )
        except ValueError:
            contract_version_id = None
        action = request.form.get("action", "accept")
        common = {
            "list_name": request.form.get("list_name", "") or None,
            "rule_index": rule_index,
            "expected": request.form.get("expected", ""),
            "arrived": request.form.get("arrived", ""),
            "run_id": run_id,
            "contract_version_id": contract_version_id,
        }
        if action == "dismiss":
            _version, error = store.dismiss_group_rename(
                db_path, dataset_id, session["user_id"], **common
            )
        elif action in ("accept", "accept_both"):
            transition_deliveries = transition_days = None
            if action == "accept_both":
                try:
                    amount = int(
                        request.form.get("transition_amount", "")
                    )
                except ValueError:
                    amount = None
                unit = request.form.get("transition_unit", "")
                if unit == "deliveries":
                    transition_deliveries = amount
                elif unit == "days":
                    transition_days = amount
                else:
                    amount = None
                if amount is None:
                    return _render_dataset(
                        dataset,
                        "Pick how long both names stay: a number "
                        "of deliveries or a number of days.",
                    ), 400
            _version, error = store.accept_group_rename(
                db_path,
                dataset_id,
                session["user_id"],
                transition_deliveries=transition_deliveries,
                transition_days=transition_days,
                **common,
            )
        else:
            return _render_dataset(
                dataset, "Pick accept, accept both, or dismiss."
            ), 400
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#group-renames"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements",
        methods=["POST"],
    )
    @login_required
    def dataset_acknowledge_warning(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        try:
            run_id = int(request.form.get("run_id", ""))
        except ValueError:
            run_id = None
        # value_scope=all acknowledges every value for the column
        # and rule; value_scope=value only the exact value shown.
        # group_scope=group acknowledges one named group's
        # warnings under a grouped rule (column carries the
        # group-by column); group_scope=all is the whole rule.
        group = None
        column_name = request.form.get("column", "")
        if request.form.get("group_scope") == "group":
            group = request.form.get("group", "")
            column_name = request.form.get("group_by", "")
            value = None
        else:
            value = (
                None
                if request.form.get("value_scope") == "all"
                else request.form.get("value", "")
            )
        _ack_id, error = store.create_warning_acknowledgement(
            db_path,
            dataset_id,
            session["user_id"],
            column_name,
            request.form.get("rule", ""),
            value=value,
            group=group,
            rule_fingerprint=(
                request.form.get("rule_fingerprint") or None
            ),
            note=request.form.get("note", ""),
            scope=request.form.get("scope", ""),
            run_id=run_id,
            materiality_percent=request.form.get(
                "materiality_percent", ""
            ),
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/revoke",
        methods=["POST"],
    )
    @login_required
    def dataset_revoke_acknowledgement(dataset_id, ack_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        if not store.revoke_warning_acknowledgement(
            db_path, ack_id, dataset_id, session["user_id"]
        ):
            return _render_dataset(
                dataset,
                "That acknowledgement is no longer active.",
            ), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/ceiling",
        methods=["POST"],
    )
    @login_required
    def dataset_raise_acknowledgement_ceiling(dataset_id, ack_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        try:
            ceiling = int(request.form.get("ceiling", ""))
        except ValueError:
            ceiling = None
        _ok, error = store.raise_acknowledgement_ceiling(
            db_path, ack_id, dataset_id, session["user_id"], ceiling
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/renew",
        methods=["POST"],
    )
    @login_required
    def dataset_renew_acknowledgement(dataset_id, ack_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        _ok, error = store.renew_acknowledgement(
            db_path, ack_id, dataset_id, session["user_id"]
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/deviation-bound",
        methods=["POST"],
    )
    @login_required
    def dataset_raise_acknowledgement_deviation_bound(
        dataset_id, ack_id
    ):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        _ok, error = store.raise_acknowledgement_deviation_bound(
            db_path, ack_id, dataset_id, session["user_id"],
            request.form.get("deviation_bound", ""),
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/materiality",
        methods=["POST"],
    )
    @login_required
    def dataset_set_acknowledgement_materiality(dataset_id, ack_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        _ok, error = store.set_acknowledgement_materiality(
            db_path, ack_id, dataset_id, session["user_id"],
            request.form.get("materiality_percent", ""),
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/aggregate-cap",
        methods=["POST"],
    )
    @login_required
    def dataset_set_ack_aggregate_cap(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        raw = request.form.get("aggregate_cap", "").strip()
        if raw == "":
            cap = None
        else:
            try:
                cap = int(raw)
            except ValueError:
                cap = -1
        _ok, error = store.set_ack_aggregate_cap(
            db_path, dataset_id, session["user_id"], cap
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/aggregate-deviation-cap",
        methods=["POST"],
    )
    @login_required
    def dataset_set_ack_aggregate_deviation_cap(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        raw = request.form.get(
            "aggregate_deviation_cap", ""
        ).strip()
        _ok, error = store.set_ack_aggregate_deviation_cap(
            db_path, dataset_id, session["user_id"],
            raw if raw else None,
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    def _ack_provisional_action(dataset_id, ack_id, action):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        if action == "confirm":
            _ok, error = (
                store.confirm_backfill_acknowledgement(
                    db_path, ack_id, dataset_id,
                    session["user_id"],
                )
            )
        elif action == "rollback":
            _ok, error = (
                store.rollback_backfill_acknowledgement(
                    db_path, ack_id, dataset_id,
                    session["user_id"],
                )
            )
        else:
            ceiling_raw = request.form.get(
                "ceiling", ""
            ).strip()
            bound_raw = request.form.get(
                "deviation_bound", ""
            ).strip()
            try:
                ceiling = (
                    int(ceiling_raw) if ceiling_raw else None
                )
            except ValueError:
                ceiling = -1
            _ok, error = (
                store.adjust_backfill_acknowledgement(
                    db_path, ack_id, dataset_id,
                    session["user_id"],
                    ceiling=ceiling,
                    deviation_bound=bound_raw or None,
                )
            )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/backfill-confirm",
        methods=["POST"],
    )
    @login_required
    def dataset_confirm_backfill(dataset_id, ack_id):
        return _ack_provisional_action(
            dataset_id, ack_id, "confirm"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/backfill-adjust",
        methods=["POST"],
    )
    @login_required
    def dataset_adjust_backfill(dataset_id, ack_id):
        return _ack_provisional_action(
            dataset_id, ack_id, "adjust"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/backfill-rollback",
        methods=["POST"],
    )
    @login_required
    def dataset_rollback_backfill(dataset_id, ack_id):
        return _ack_provisional_action(
            dataset_id, ack_id, "rollback"
        )

    @app.route(
        "/datasets/<int:dataset_id>/warning-acknowledgements"
        "/<int:ack_id>/review-snooze",
        methods=["POST"],
    )
    @login_required
    def dataset_snooze_review(dataset_id, ack_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        _ok, error = store.snooze_ack_review_deadline(
            db_path, ack_id, dataset_id, session["user_id"],
            request.form.get("reason", ""),
        )
        if not _ok:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "#warning-acknowledgements"
        )

    @app.route(
        "/datasets/<int:dataset_id>/archive", methods=["POST"]
    )
    @login_required
    def dataset_archive(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        _ok, error = store.set_dataset_archived(
            db_path, dataset_id, session["user_id"], True
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
        )

    @app.route(
        "/datasets/<int:dataset_id>/unarchive", methods=["POST"]
    )
    @login_required
    def dataset_unarchive(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        _ok, error = store.set_dataset_archived(
            db_path, dataset_id, session["user_id"], False
        )
        if error:
            return _render_dataset(dataset, error), 400
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
        )

    @app.route("/digest")
    @login_required
    def weekly_digest():
        return render_template(
            "digest.html",
            digest=digest.weekly_digest(db_path, session["user_id"]),
        )

    @app.route("/alerts")
    @login_required
    def alerts():
        user_alerts = store.list_alerts(db_path, session["user_id"])
        datasets = store.list_datasets(db_path, session["user_id"])
        return render_template(
            "alerts.html",
            alerts=user_alerts,
            has_datasets=bool(datasets),
            first_dataset=datasets[0] if datasets else None,
        )

    @app.route("/alerts/<int:alert_id>/acknowledge", methods=["POST"])
    @login_required
    def alert_acknowledge(alert_id):
        if not store.acknowledge_alert(db_path, alert_id, session["user_id"]):
            abort(404)
        return redirect(url_for("alerts"))

    @app.route("/runs/<int:run_id>")
    @login_required
    def run_detail(run_id, new_share_url=None):
        run = store.get_run(db_path, run_id)
        if run is None:
            abort(404)
        dataset = store.get_dataset(db_path, run["dataset_id"])
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        previous = store.previous_run_summary(db_path, run["dataset_id"], run_id)
        return render_template(
            "run.html",
            run=run,
            dataset_name=dataset["name"],
            show_truncated=(run["violations_total"] > 200),
            new_share_url=new_share_url,
            diff=engine.run_diff(run, previous),
            verification_code=print_identity.verification_code(
                run["id"], run["score"], dataset["name"],
                run.get("contract_version_no"), run["created_at"]),
            is_sample=bool(dataset.get("is_sample")),
        )

    @app.route("/runs/<int:run_id>/export")
    @login_required
    def run_export(run_id):
        run = store.get_run(db_path, run_id)
        if run is None:
            abort(404)
        dataset = store.get_dataset(db_path, run["dataset_id"])
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)

        output = io.StringIO()
        writer = csv.writer(output)
        fields = (
            "row", "rule", "severity", "message", "value", "acknowledged",
        )
        writer.writerow([recurring._csv_safe(field) for field in fields])
        for v in run["violations"]:
            row = [
                "yes" if v.get("acknowledged") else ""
                if field == "acknowledged"
                else v.get(field, "")
                for field in fields
            ]
            writer.writerow([recurring._csv_safe(cell) for cell in row])
        if run["violations_truncated"]:
            writer.writerow(
                ["", "truncated", "", engine.truncation_notice(run), "", ""]
            )

        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="run-{run_id}-violations.csv"'
            },
        )

    @app.route("/api/datasets/<int:dataset_id>/runs")
    @login_required
    def api_dataset_runs(dataset_id):
        dataset = store.get_dataset(db_path, dataset_id)
        if dataset is None or dataset["user_id"] != session["user_id"]:
            abort(404)
        # One extra summary so the oldest listed run still gets its diff.
        summaries = store.run_summaries(db_path, dataset_id, limit=21)
        runs = []
        for index, summary in enumerate(summaries[:20]):
            previous = summaries[index + 1] if index + 1 < len(summaries) else None
            runs.append({
                "id": summary["id"],
                "filename": summary["filename"],
                "score": summary["score"],
                "errors": summary["errors"],
                "warnings": summary["warnings"],
                "acknowledged_warnings": summary.get(
                    "acknowledged_warnings", 0
                ),
                "acknowledgement_excess_warnings": summary.get(
                    "acknowledgement_excess_warnings", 0
                ),
                "acknowledgement_aggregate_excess_warnings": (
                    summary.get(
                        "acknowledgement_aggregate_excess_warnings", 0
                    )
                ),
                "acknowledgement_deviation_excess_warnings": (
                    summary.get(
                        "acknowledgement_deviation_excess_warnings", 0
                    )
                ),
                "acknowledgement_aggregate_deviation_excess_warnings": (
                    summary.get(
                        "acknowledgement_aggregate_deviation_excess_warnings",
                        0,
                    )
                ),
                # Precedence counts each excess warning once;
                # guard counts every guard that fired and does
                # not add up to the excess total.
                "acknowledgement_excess_reasons": summary.get(
                    "acknowledgement_excess_reasons", {}
                ),
                "acknowledgement_guard_reasons": summary.get(
                    "acknowledgement_guard_reasons", {}
                ),
                "total_rows": summary["total_rows"],
                "created_at": summary["created_at"],
                "contract_version_id": summary["contract_version_id"],
                "contract_version_no": summary["contract_version_no"],
                "duplicate_of_run_id": summary.get("duplicate_of_run_id"),
                "diff": engine.run_diff(summary, previous),
            })
        return jsonify(runs)

    trust.register_routes(app, db_path, login_required, _parse_contract_form,
                          _render_dataset, LoginRateLimiter(),
                          rule_rows=_rule_rows,
                          builder_rule_prefill=_builder_rule_prefill,
                          list_rows=_list_rows,
                          builder_list_prefill=_builder_list_prefill,
                          builder_prefill=_builder_prefill)

    # Scheduled monitoring runs while the server is running. One thread per
    # app, started once; skipped entirely when DATAWATCH_NO_SCHEDULER=1
    # (tests set this so test apps never spawn threads).
    if os.environ.get("DATAWATCH_NO_SCHEDULER") != "1" and not app.config.get(
        "_SCHEDULER_STARTED"
    ):
        monitor.start_scheduler(db_path)
        app.config["_SCHEDULER_STARTED"] = True

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5001,
        debug=os.environ.get("DATAWATCH_DEBUG") == "1",
    )
