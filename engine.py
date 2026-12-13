import csv
import datetime
import hashlib
import io
import json
import math
import re
import threading
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, localcontext
from functools import wraps

import redos


MAX_TEXT = 5_000_000
MAX_ROWS = 20_000
MAX_SCANNED_ROWS = 25_000
MAX_HEADER = 200
MAX_RAW_WIDTH = 1_000
MAX_COLUMNS = 100
MAX_CELL = 50_000
MAX_CELLS = 500_000
MAX_VIOLATIONS = 5_000
MAX_NAME = 120
MAX_COLUMN_NAME = 100
MAX_ALLOWED = 100
MAX_ALLOWED_VALUE = 200
MAX_ALLOWED_TEXT = 100_000
# Header aliases: alternate names a client may send for one contract
# column (Email Address becomes email). Matching is exact and
# case-sensitive, like contract column names themselves; headers are
# stripped of surrounding whitespace at parse time on every path.
MAX_ALIASES = 5
MAX_ALIAS_TEXT = 10_000
MAX_LIMIT = 100
MAX_FILENAME = 255
# XLSX decompression budget, shared by the free checker and every
# authenticated path. Declared zip sizes can lie, so entries are really
# decompressed against this budget before openpyxl sees the file.
XLSX_MAX_UNCOMPRESSED = 50 * 1024 * 1024
XLSX_MAX_ENTRIES = 1000
# openpyxl is slow at the cell cap; a wall-clock bound keeps one workbook
# from holding a validation slot (or the scheduler thread) for minutes.
XLSX_PARSE_DEADLINE = 60  # seconds
XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)
JSON_CONTENT_TYPES = frozenset(
    ("application/json", "application/x-ndjson", "application/ndjson")
)
# Same wall-clock bound as XLSX: one delivery must not hold a validation
# slot (or the scheduler thread) for minutes.
JSON_PARSE_DEADLINE = 60  # seconds
# Key-count bounds are enforced by a pre-scan before decoding: the C
# scanner builds every key/value pair of an object before the
# object_pairs_hook runs, so a single 400k-key object materialized
# ~120 MB before the per-object cap could refuse it. Bodies at or
# below this size cannot hold enough keys to matter and skip the scan.
JSON_PRECHECK_MIN_BYTES = 65_536
# A structural segment (between braces) longer than this with no row
# boundary inside suggests one giant object; it only triggers the
# exact scan, which is what actually refuses.
JSON_SEGMENT_TRIGGER = 262_144
TYPES = frozenset(("string", "integer", "number", "boolean", "date", "email"))
# Delimiters the shared text parser can sniff. Comma is the stored form;
# semicolon, tab, and pipe deliveries are normalized to comma CSV.
DELIMITERS = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}
# Contract-declared date order for slash dates. Undeclared slash dates
# are accepted only when one part is over 12, so the order is provable;
# an ambiguous value such as 03/04/2026 is flagged, never guessed.
DATE_FORMATS = frozenset(("iso", "mdy", "dmy"))
# Per-column severity: "error" (default) fails the delivery; "warning"
# is reported and counted separately, never fails the delivery, never
# puts a row in the bad-rows export, and weighs a quarter of an error
# in the score (see validate). Structural problems that make the file
# ambiguous (alias conflicts) stay errors regardless of column severity.
SEVERITIES = frozenset(("error", "warning"))
WARNING_SCORE_WEIGHT = 0.25
# Per-rule severity overrides live under a column's "severity_rules"
# map, omitted when empty so existing contracts keep their exact
# shape. Keys name the rule kinds a column check can break; "missing"
# is the missing-column check (violation rule "missing_column").
# Alias conflicts are structural and always errors, so they have no
# override. Cross-field rules carry their own "severity", stored
# only when warning.
SEVERITY_RULES = (
    "required", "type", "range", "pattern", "allowed", "unique", "missing",
)


def column_rule_severity(column, rule):
    """Effective severity of one column rule: the per-rule override
    when set, else the column severity, else error."""
    overrides = column.get("severity_rules")
    if isinstance(overrides, dict):
        override = overrides.get(rule)
        if override in SEVERITIES:
            return override
    severity = column.get("severity")
    return severity if severity in SEVERITIES else "error"

# Cross-field rules: contract-level checks between columns of one row
# (due date on or after issue date, clicks not over impressions,
# quantity times price equals line total, a column required when
# another holds a value) and aggregate checks over the whole file
# (line items sum to the invoice total, debits balance credits, the
# total or row count stays in an expected band, a key repeats only
# across groups, each group's lines sum to its subtotal). Sum,
# balance, and total-band rules can count only rows matching a
# filter (paid invoices only). A small fixed set, no expression
# language. They live under the contract's "cross_rules" key,
# omitted when empty so rule-free contracts keep their exact shape.
MAX_CROSS_RULES = 20
CROSS_RULE_KINDS = frozenset((
    "date_order", "compare", "product", "required_if",
    "sum_equals", "balance", "total_band", "row_count_band",
    "group_unique", "group_sum_equals", "group_count_band",
))
# Kinds that accept an optional row filter (filter_column plus
# filter_values): only matching rows count toward the aggregate.
FILTERABLE_KINDS = frozenset((
    "sum_equals", "balance", "total_band",
    "group_unique", "group_sum_equals", "group_count_band",
))
MAX_FILTER_VALUES = 10
# Group kinds that accept an expected-group list: groups that must
# arrive in every delivery, so a missing location or account flags
# instead of passing silently. Strict mode also flags groups that
# arrive without being listed.
GROUP_KINDS = frozenset((
    "group_unique", "group_sum_equals", "group_count_band",
))
MAX_EXPECTED_GROUPS = 200
# Named expected lists live on the contract under "expected_lists"
# (name to values) so several grouped rules share one list and the
# values cannot drift apart rule by rule. A rule references a list
# with "expected_list" instead of embedding "expected_groups";
# embedded lists keep working. Editing a list is a contract change
# like any other: new version, acknowledgements reactivated.
MAX_EXPECTED_LISTS = 20
MAX_EXPECTED_LIST_NAME = 64
# Failing groups each produce a violation so error counts stay
# exact against the per-group check count; the retained-violation
# cap bounds how many are listed, with truncation disclosed.
COMPARE_OPS = frozenset(("lte", "gte", "eq"))
MAX_TOLERANCE = 1_000_000_000
# Aggregate constants (expected totals, band bounds) stay under the
# exact-integer limit of a JSON number, so a saved rule means the
# same total after every round-trip.
MAX_AGGREGATE_VALUE = 10 ** 15

# Shared by authenticated runs and the checker. Never wait while holding a
# request or scheduler thread. Two admitted jobs fit the single worker budget.
_validation_slots = threading.BoundedSemaphore(2)


class ValidationBusy(ValueError):
    pass


def validation_job(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not _validation_slots.acquire(blocking=False):
            raise ValidationBusy("Validation is busy. Try again shortly.")
        try:
            return fn(*args, **kwargs)
        finally:
            _validation_slots.release()

    return wrapped


def shorten(value, limit=1000):
    marker = " [truncated]"
    if value is not None and len(value) > limit:
        return value[:limit - len(marker)] + marker
    return value


def validate_contract(contract, *, name=None, check_patterns=False):
    if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= MAX_NAME):
        raise ValueError(f"Dataset name must be 1 to {MAX_NAME} characters.")
    columns = contract.get("columns", [])
    if not isinstance(columns, list) or len(columns) > MAX_COLUMNS:
        raise ValueError(f"A contract can have up to {MAX_COLUMNS} columns.")
    seen = set()
    claimed = {}  # header name -> contract column that claims it
    allowed_text = 0
    alias_text = 0
    for column in columns:
        if not isinstance(column, dict):
            raise ValueError("Invalid contract column.")
        label = column.get("name")
        if not isinstance(label, str) or not 1 <= len(label) <= MAX_COLUMN_NAME:
            raise ValueError(f"Column names must be 1 to {MAX_COLUMN_NAME} characters.")
        if label in seen:
            raise ValueError(f"Column {label!r} is listed twice.")
        seen.add(label)
        if label in claimed:
            raise ValueError(
                f"Column {label!r} is already an alias of "
                f"{claimed[label]!r}; one header cannot feed two columns."
            )
        claimed[label] = label
        aliases = column.get("aliases")
        if aliases is not None:
            if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES:
                raise ValueError(
                    f"A column can have up to {MAX_ALIASES} header aliases."
                )
            for alias in aliases:
                if (
                    not isinstance(alias, str)
                    or not 1 <= len(alias) <= MAX_COLUMN_NAME
                    or alias != alias.strip()
                ):
                    raise ValueError(
                        f"Header aliases must be 1 to {MAX_COLUMN_NAME} "
                        "characters with no surrounding whitespace."
                    )
                alias_text += len(alias)
                if alias_text > MAX_ALIAS_TEXT:
                    raise ValueError(
                        f"Header aliases can have up to "
                        f"{MAX_ALIAS_TEXT:,} characters per contract."
                    )
                if alias == label:
                    raise ValueError(
                        f"Alias {alias!r} repeats the column name."
                    )
                if alias in claimed:
                    raise ValueError(
                        f"Alias {alias!r} for {label!r} is already "
                        f"claimed by {claimed[alias]!r}; one header "
                        "cannot feed two columns."
                    )
                claimed[alias] = label
        kind = column.get("type", "string")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError(f"Invalid column type for {label!r}.")
        date_format = column.get("date_format")
        if date_format is not None:
            if date_format not in DATE_FORMATS:
                raise ValueError(
                    f"Invalid date format for {label!r}; use iso, mdy, or dmy."
                )
            if kind != "date":
                raise ValueError(
                    f"Date format for {label!r} needs a date column."
                )
        severity = column.get("severity")
        if severity is not None and severity not in SEVERITIES:
            raise ValueError(
                f"Invalid severity for {label!r}; use error or warning."
            )
        severity_rules = column.get("severity_rules")
        if severity_rules is not None:
            if not isinstance(severity_rules, dict):
                raise ValueError(
                    f"Per-rule severity for {label!r} must be a map "
                    "of rule kind to error or warning."
                )
            for rule_kind, rule_severity in severity_rules.items():
                if rule_kind not in SEVERITY_RULES:
                    raise ValueError(
                        f"Unknown rule kind {rule_kind!r} in per-rule "
                        f"severity for {label!r}; use one of "
                        f"{', '.join(SEVERITY_RULES)}."
                    )
                if rule_severity not in SEVERITIES:
                    raise ValueError(
                        f"Invalid {rule_kind} severity for {label!r}; "
                        "use error or warning."
                    )
        if any(type(column.get(key, False)) is not bool for key in ("required", "unique")):
            raise ValueError("Required and unique must be booleans.")
        allowed = column.get("allowed")
        if allowed is not None:
            if not isinstance(allowed, list) or len(allowed) > MAX_ALLOWED:
                raise ValueError(f"A column can have up to {MAX_ALLOWED} allowed values.")
            for value in allowed:
                if not isinstance(value, str) or len(value) > MAX_ALLOWED_VALUE:
                    raise ValueError(f"Allowed values can have up to {MAX_ALLOWED_VALUE} characters.")
                allowed_text += len(value)
            if allowed_text > MAX_ALLOWED_TEXT:
                raise ValueError(f"Allowed values can have up to {MAX_ALLOWED_TEXT:,} characters per contract.")
        for key in ("min", "max"):
            value = column.get(key)
            if value is None:
                continue
            if type(value) not in (int, float, str):
                raise ValueError("Invalid min/max value.")
            if isinstance(value, int) and value.bit_length() > 333:
                raise ValueError("Min/max value is too large.")
            if len(str(value)) > MAX_LIMIT:
                raise ValueError(f"Min/max values can have up to {MAX_LIMIT} characters.")
            if kind in ("integer", "number") or isinstance(value, (int, float)):
                try:
                    finite = math.isfinite(float(value))
                except (ValueError, OverflowError):
                    finite = False
                if not finite:
                    raise ValueError("Min/max must be a finite number.")
        pattern = column.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str) or len(pattern) > redos.MAX_PATTERN_LENGTH:
                raise ValueError(f"Patterns can have up to {redos.MAX_PATTERN_LENGTH} characters.")
            if pattern and check_patterns:
                try:
                    redos.validate_pattern(pattern)
                except redos.PatternUnsafeError as exc:
                    raise ValueError(f"Pattern for {label!r} is not allowed: {exc}") from exc
    _validate_expected_lists(contract)
    _validate_cross_rules(contract, columns)


def _semantic_number(value):
    """Canonical form for a numeric contract value, so 0, 0.0, and
    "0" compare equal. Non-numeric values pass through unchanged."""
    if isinstance(value, bool) or value is None:
        return value
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return value
    if not number.is_finite():
        return value
    if number == 0:
        number = Decimal(0)
    return ("number", format(number.normalize(), "f"))


def _semantic_column(column):
    """One column with explicit defaults dropped and unordered
    lists sorted, so two spellings of the same checks compare
    equal. Column order itself stays significant."""
    if not isinstance(column, dict):
        return column
    result = {}
    for key, value in column.items():
        if key == "type" and value == "string":
            continue
        if key in ("required", "unique") and value is False:
            continue
        if key in (
            "min", "max", "pattern", "allowed", "aliases",
            "date_format",
        ) and value is None:
            continue
        if key == "severity" and value == "error":
            continue
        if key == "allowed" and isinstance(value, list):
            value = sorted(set(value))
            if not value:
                continue
        if key == "aliases" and isinstance(value, list) and not value:
            continue
        if key in ("min", "max") and column.get("type") in (
            "integer", "number",
        ):
            value = _semantic_number(value)
        result[key] = value
    overrides = result.get("severity_rules")
    if isinstance(overrides, dict):
        base = column.get("severity")
        base = base if base in SEVERITIES else "error"
        overrides = {
            kind: severity
            for kind, severity in overrides.items()
            if severity != base
        }
        if overrides:
            result["severity_rules"] = overrides
        else:
            result.pop("severity_rules", None)
    return result


def _semantic_cross_rule(rule):
    """One cross-field rule with explicit defaults dropped and
    unordered lists sorted."""
    if not isinstance(rule, dict):
        return rule
    result = {}
    for key, value in rule.items():
        if key.startswith("_"):
            # Judging-only attachments (rename aliases) are not
            # contract content and never change rule identity.
            continue
        if key == "severity" and value == "error":
            continue
        if key in ("tolerance", "relative_tolerance") and (
            value is None or value == 0
        ):
            continue
        if key == "strict_groups" and value is not True:
            continue
        if key in (
            "expected", "expected_column", "filter_column",
            "filter_values", "expected_groups", "min", "max",
            "min_rows", "max_rows",
        ) and value is None:
            continue
        if key in ("filter_values", "expected_groups") and isinstance(
            value, list
        ):
            value = sorted(set(value))
        if key in (
            "expected", "min", "max", "tolerance",
            "relative_tolerance",
        ):
            value = _semantic_number(value)
        result[key] = value
    return result


def contracts_semantically_equal(first, second):
    """True when two contracts check exactly the same things,
    even if spelled differently: allowed-list order, alias order,
    filter and expected-group order, and explicit-versus-omitted
    defaults do not count as changes. Used by the no-op save
    guard so a cosmetic edit creates no version and reactivates
    no warning acknowledgements."""
    def normalized(contract):
        if not isinstance(contract, dict):
            return contract
        result = {}
        for key, value in contract.items():
            if key == "columns":
                value = [
                    _semantic_column(column)
                    for column in (value or [])
                ]
            elif key == "cross_rules":
                value = [
                    _semantic_cross_rule(rule)
                    for rule in (value or [])
                ]
                if not value:
                    continue
            result[key] = value
        result.setdefault("columns", [])
        return result

    return normalized(first) == normalized(second)


def cross_rule_fingerprint(rule):
    """Stable identity for one cross-field rule instance: every
    parameter that changes what it checks, severity excluded
    (severity is bound by the contract version). Acknowledgements
    key to this so accepting one rule's warnings never suppresses
    a different rule that shares its kind and columns."""
    normalized = _semantic_cross_rule(
        {k: v for k, v in (rule or {}).items() if k != "severity"}
    )
    canonical = json.dumps(
        normalized, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


class _RuleViolations:
    """Violation sink stamping one rule's fingerprint."""

    def __init__(self, sink, fingerprint):
        self._sink = sink
        self._fingerprint = fingerprint

    def append(self, violation):
        violation["rule_fingerprint"] = self._fingerprint
        self._sink.append(violation)


def cross_rule_columns(rule):
    """Column names a cross-field rule references, in reading order."""
    kind = rule.get("kind") if isinstance(rule, dict) else None
    if kind in ("date_order", "compare"):
        return [rule.get("left"), rule.get("right")]
    if kind == "product":
        return [rule.get("left"), rule.get("right"), rule.get("result")]
    if kind == "required_if":
        return [rule.get("when_column"), rule.get("column")]
    if kind == "sum_equals":
        names = [rule.get("column")]
        if rule.get("expected_column") is not None:
            names.append(rule.get("expected_column"))
    elif kind == "total_band":
        names = [rule.get("column")]
    elif kind == "balance":
        names = [rule.get("left"), rule.get("right")]
    elif kind == "group_unique":
        names = [rule.get("column"), rule.get("group_by")]
    elif kind == "group_sum_equals":
        names = [rule.get("column"), rule.get("group_by")]
        if rule.get("expected_column") is not None:
            names.append(rule.get("expected_column"))
    elif kind == "group_count_band":
        names = [rule.get("group_by")]
    else:
        return []
    if rule.get("filter_column") is not None:
        names.append(rule.get("filter_column"))
    return names


def _validate_tolerance(rule, key, maximum):
    value = rule.get(key)
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or value > maximum
    ):
        raise ValueError(
            f"Cross-field rule {key} must be a number from 0 to {maximum:g}."
        )


def _require_numeric(types, names, label):
    for name in names:
        if types[name] not in ("integer", "number"):
            raise ValueError(
                f"{label} needs numeric columns; "
                f"{name!r} is {types[name]}."
            )


def _validate_aggregate_value(rule, key):
    value = rule.get(key)
    if value is None:
        return
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or abs(value) > MAX_AGGREGATE_VALUE
    ):
        raise ValueError(
            f"Cross-field rule {key} must be a number from "
            f"-{MAX_AGGREGATE_VALUE:g} to {MAX_AGGREGATE_VALUE:g}."
        )


def _validate_band(rule, low_key, high_key, label):
    _validate_aggregate_value(rule, low_key)
    _validate_aggregate_value(rule, high_key)
    if rule.get(low_key) is None and rule.get(high_key) is None:
        raise ValueError(
            f"A {label.lower()} needs a minimum, a maximum, or both."
        )
    if (
        rule.get(low_key) is not None
        and rule.get(high_key) is not None
        and rule[low_key] > rule[high_key]
    ):
        raise ValueError(f"{label} minimum is above its maximum.")


def _validate_filter(rule, columns):
    """Optional row filter on aggregate and grouped rules.

    filter_column plus filter_values: only rows whose filter cell
    exactly matches one of the values count toward the aggregate.
    A value outside the filter column's allowed list is dead on
    arrival (no clean row can match), so it is rejected at save
    like a required-if trigger.
    """
    kind = rule.get("kind")
    filter_column = rule.get("filter_column")
    filter_values = rule.get("filter_values")
    if filter_column is None and filter_values is None:
        return
    if kind not in FILTERABLE_KINDS:
        raise ValueError(
            "Only sum, balance, total band, and grouped rules can "
            "count filtered rows."
        )
    if (filter_column is None) != (filter_values is None):
        raise ValueError(
            "A filtered rule needs both a filter column and the "
            "values that count."
        )
    if (
        not isinstance(filter_values, list)
        or not 1 <= len(filter_values) <= MAX_FILTER_VALUES
        or any(
            not isinstance(value, str)
            or not value
            or value != value.strip()
            or "\n" in value
            or "\r" in value
            or len(value) > MAX_ALLOWED_VALUE
            for value in filter_values
        )
        or len(set(filter_values)) != len(filter_values)
    ):
        raise ValueError(
            f"Filter values must be 1 to {MAX_FILTER_VALUES} "
            f"different values of 1 to {MAX_ALLOWED_VALUE} "
            "characters, with no leading or trailing spaces or "
            "line breaks."
        )
    allowed = next(
        (
            column.get("allowed")
            for column in columns
            if isinstance(column, dict)
            and column.get("name") == filter_column
        ),
        None,
    )
    if allowed:
        dead = [v for v in filter_values if v not in allowed]
        if dead:
            raise ValueError(
                f"Filter value {dead[0]!r} is not one of "
                f"{filter_column!r}'s allowed values, so no clean "
                "row could ever count."
            )



def group_values_problem(values):
    """True when a group value list breaks the shared shape rules."""
    return (
        not isinstance(values, list)
        or not 1 <= len(values) <= MAX_EXPECTED_GROUPS
        or any(
            not isinstance(value, str)
            or not value
            or value != value.strip()
            or "\n" in value
            or "\r" in value
            or len(value) > MAX_ALLOWED_VALUE
            for value in values
        )
        or len(set(values)) != len(values)
    )


def _validate_expected_lists(contract):
    """Named expected lists on the contract: name to group values.

    The lists are part of the contract, so they version, export,
    import, clone, and diff with it, and editing one reactivates
    acknowledgements like any contract change. An unused list is
    allowed (the owner may stage it before wiring a rule), but its
    shape is still checked so a broken list cannot sit dormant.
    """
    lists = contract.get("expected_lists")
    if lists is None:
        return
    if not isinstance(lists, dict) or len(lists) > MAX_EXPECTED_LISTS:
        raise ValueError(
            f"A contract can have up to {MAX_EXPECTED_LISTS} "
            "named expected lists."
        )
    for name, values in lists.items():
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= MAX_EXPECTED_LIST_NAME
            or name != name.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
        ):
            raise ValueError(
                "Expected list names must be 1 to "
                f"{MAX_EXPECTED_LIST_NAME} characters with no "
                "surrounding spaces or control characters."
            )
        if group_values_problem(values):
            raise ValueError(
                f"Expected list {name!r} must hold 1 to "
                f"{MAX_EXPECTED_GROUPS} different values of 1 to "
                f"{MAX_ALLOWED_VALUE} characters, with no leading "
                "or trailing spaces or line breaks."
            )


def expected_group_values(contract, rule):
    """The expected groups a rule checks: its embedded list, or the
    named contract list it references. Empty when the rule expects
    nothing or the reference dangles (validation rejects dangling
    references at save; evaluation stays silent rather than crash
    on a legacy contract)."""
    embedded = rule.get("expected_groups")
    if embedded:
        return list(embedded)
    name = rule.get("expected_list")
    lists = (contract or {}).get("expected_lists")
    if isinstance(name, str) and isinstance(lists, dict):
        values = lists.get(name)
        if isinstance(values, list):
            return list(values)
    return []


def materialize_expected_list(contract, rule):
    """Rule copy with a named-list reference resolved to values.

    Evaluation and presence checks work on values; the reference
    stays in the saved contract so one list edit reaches every
    rule that names it.
    """
    if not rule.get("expected_list"):
        return rule
    resolved = dict(rule)
    resolved["expected_groups"] = expected_group_values(contract, rule)
    return resolved


def _normalize_group_name(value):
    """Name folded for rename comparison: case, spacing, and
    punctuation differences disappear, so "North-West", "north west",
    and "NORTH  WEST" all read as the same group typed differently."""
    folded = re.sub(r"[^0-9a-z]+", " ", value.casefold())
    return " ".join(folded.split())


def _edit_distance(left, right):
    """Optimal string alignment distance: insert, delete, substitute,
    or transpose adjacent characters, each costing one. A transposed
    pair ("Nroth" for "North") is one typo, not two."""
    rows = [list(range(len(right) + 1))]
    for i, lch in enumerate(left, 1):
        row = [i]
        for j, rch in enumerate(right, 1):
            cost = 0 if lch == rch else 1
            best = min(
                rows[i - 1][j] + 1,
                row[j - 1] + 1,
                rows[i - 1][j - 1] + cost,
            )
            if (
                i > 1 and j > 1
                and lch == right[j - 2] and left[i - 2] == rch
            ):
                best = min(best, rows[i - 2][j - 2] + 1)
            row.append(best)
        rows.append(row)
    return rows[-1][-1]


def group_names_look_alike(expected, arrived):
    """True when an arrived group reads as a mistyped expected one.

    Equal after folding case, spacing, and punctuation, or within a
    small edit distance: one edit for names up to six characters,
    two for longer names, and never half the name or more, so short
    distinct codes (A1 against A2 is one edit on two characters,
    half the name) do not pair.
    """
    if expected == arrived:
        return False
    folded_expected = _normalize_group_name(expected)
    folded_arrived = _normalize_group_name(arrived)
    if not folded_expected or not folded_arrived:
        return False
    if folded_expected == folded_arrived:
        return True
    # Names differing only in their numbers are distinct groups
    # (Store 1001 against Store 1002, FY2024 against FY2025), not
    # typos of each other.
    if re.sub(r"\d+", "#", folded_expected) == re.sub(
        r"\d+", "#", folded_arrived
    ):
        return False
    shortest = min(len(folded_expected), len(folded_arrived))
    if shortest < 4:
        return False
    limit = 1 if shortest <= 10 else 2
    if abs(len(folded_expected) - len(folded_arrived)) > limit:
        return False
    distance = _edit_distance(folded_expected, folded_arrived)
    return distance <= limit and distance * 2 < shortest


def pair_group_renames(missing, unexpected):
    """Pair missing expected groups with look-alike arrived groups.

    Returns {missing: arrived}. Each arrived group pairs with at
    most one missing group, closest match first (folded-equal beats
    edited, then smaller distance), so two missing names never both
    claim the same arrival. Pairing is a suggestion for the owner;
    nothing is accepted silently.
    """
    # Bound the pairing work: arrived names longer than any legal
    # expected value can never be accepted as a rename, and the
    # candidate set is capped deterministically.
    unexpected = sorted(
        name for name in unexpected
        if len(name) <= MAX_ALLOWED_VALUE
    )[:2000]
    candidates = []
    for expected in missing:
        for arrived in unexpected:
            if not group_names_look_alike(expected, arrived):
                continue
            folded = (
                _normalize_group_name(expected)
                == _normalize_group_name(arrived)
            )
            distance = _edit_distance(
                _normalize_group_name(expected),
                _normalize_group_name(arrived),
            )
            candidates.append(
                (0 if folded else 1, distance, expected, arrived)
            )
    # An ambiguous tie (two arrivals equally close to one missing
    # group) pairs nothing: guessing wrong renames the wrong group.
    best = {}
    for folded, distance, expected, _arrived in candidates:
        score = (folded, distance)
        if expected not in best or score < best[expected][0]:
            best[expected] = (score, 1)
        elif score == best[expected][0]:
            best[expected] = (score, best[expected][1] + 1)
    candidates = [
        candidate for candidate in candidates
        if best[candidate[2]][1] == 1
    ]
    pairs = {}
    claimed = set()
    for _folded, _distance, expected, arrived in sorted(candidates):
        if expected in pairs or arrived in claimed:
            continue
        pairs[expected] = arrived
        claimed.add(arrived)
    return pairs


def _validate_expected_groups(rule, columns, contract=None):
    """Optional expected groups on grouped rules.

    expected_groups embeds the values on the rule; expected_list
    names a shared list on the contract instead, so several rules
    read one list and cannot drift. Exactly one source: both set
    is ambiguous about which list governs. The groups must arrive
    in every delivery; a listed group with zero counted rows is a
    violation, so a missing location or account cannot pass
    silently. strict_groups additionally flags groups that arrive
    without being listed; present groups are still judged normally
    either way. An expected group outside the group column's
    allowed list is dead on arrival, rejected at save like a dead
    filter value. When the row filter is on the group column
    itself, an expected group the filter excludes could never
    arrive, so that combination is rejected too. A reference to a
    list the contract does not define is rejected plainly.
    """
    kind = rule.get("kind")
    embedded = rule.get("expected_groups")
    list_name = rule.get("expected_list")
    strict = rule.get("strict_groups")
    if embedded is None and list_name is None and strict is None:
        return
    if kind not in GROUP_KINDS:
        raise ValueError(
            "Only grouped rules (unique within group, group sum, "
            "rows per group) can expect named groups."
        )
    if strict is not None and strict is not True:
        raise ValueError(
            "Strict groups is either on or omitted from the rule."
        )
    if embedded is not None and list_name is not None:
        raise ValueError(
            "A grouped rule takes its expected groups from one "
            "place: the typed list or a named list, not both. "
            "Clear one of them."
        )
    if embedded is None and list_name is None:
        raise ValueError(
            "Strict groups needs the expected group list it "
            "compares against."
        )
    if list_name is not None:
        lists = (contract or {}).get("expected_lists")
        if not isinstance(list_name, str) or not isinstance(
            lists, dict
        ) or list_name not in lists:
            raise ValueError(
                f"Expected list {list_name!r} does not exist on "
                "this contract. Define it under expected group "
                "lists, or type the groups on the rule."
            )
        expected = lists[list_name]
    else:
        expected = embedded
        if group_values_problem(expected):
            raise ValueError(
                f"Expected groups must be 1 to {MAX_EXPECTED_GROUPS} "
                f"different values of 1 to {MAX_ALLOWED_VALUE} "
                "characters, with no leading or trailing spaces or "
                "line breaks."
            )
    group_by = rule.get("group_by")
    allowed = next(
        (
            column.get("allowed")
            for column in columns
            if isinstance(column, dict)
            and column.get("name") == group_by
        ),
        None,
    )
    if allowed:
        dead = [v for v in expected if v not in allowed]
        if dead:
            raise ValueError(
                f"Expected group {dead[0]!r} is not one of "
                f"{group_by!r}'s allowed values, so it could "
                "never arrive on a clean row."
            )
    if rule.get("filter_column") == group_by:
        counted = set(rule.get("filter_values") or [])
        excluded = [v for v in expected if v not in counted]
        if excluded:
            raise ValueError(
                f"Expected group {excluded[0]!r} is excluded by "
                "this rule's own filter, so it could never count; "
                "add it to the filter values or drop it from the "
                "expected groups."
            )


def expected_group_renames(contract, rows, headers):
    """Likely group renames in one delivery, for owner review.

    For each grouped rule with expected groups (embedded or named
    list), pairs a missing expected group with a look-alike arrived
    group (see pair_group_renames). Presence counts the same rows
    evaluation counts: the rule filter applies, and blank or
    type-invalid group cells do not count as arrived. headers maps
    contract column names to the file header that arrived (alias
    resolved), or None when the column did not arrive. Returns
    [{list_name, rule_index, group_by, expected, arrived}], deduped
    so rules sharing one named list suggest the rename once.
    Nothing is applied here; accepting is the owner's action.
    """
    columns = {
        column["name"]: column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    suggestions = []
    seen = set()
    for index, rule in enumerate(
        (contract or {}).get("cross_rules") or []
    ):
        if not isinstance(rule, dict):
            continue
        if rule.get("kind") not in GROUP_KINDS:
            continue
        expected = expected_group_values(contract, rule)
        if not expected:
            continue
        group_by = rule.get("group_by")
        group_column = columns.get(group_by)
        if group_column is None:
            continue
        header = headers.get(group_by)
        if header is None:
            present = set()
        else:
            if rule.get("filter_column") is not None and (
                headers.get(rule["filter_column"]) is None
            ):
                # Evaluation skips the rule whole when a referenced
                # column did not arrive; no presence, no pairing.
                continue
            matched, _filtered, _skipped = _filtered_rows(
                rule, rows, columns, headers
            )
            present = set()
            for _index, row in matched:
                group = row.get(header, "")
                if group and type_is_valid(
                    group,
                    group_column.get("type", "string"),
                    group_column.get("date_format"),
                ):
                    present.add(group)
        missing = [g for g in expected if g not in present]
        unexpected = [g for g in present if g not in set(expected)]
        for old, new in pair_group_renames(missing, unexpected).items():
            list_name = rule.get("expected_list")
            key = (list_name or index, old, new)
            if key in seen:
                continue
            seen.add(key)
            suggestions.append(
                {
                    "list_name": list_name,
                    "rule_index": index,
                    "group_by": group_by,
                    "expected": old,
                    "arrived": new,
                }
            )
    return suggestions

def _validate_cross_rules(contract, columns):
    rules = contract.get("cross_rules")
    if rules is None:
        return
    if not isinstance(rules, list) or len(rules) > MAX_CROSS_RULES:
        raise ValueError(
            f"A contract can have up to {MAX_CROSS_RULES} cross-field rules."
        )
    types = {
        column["name"]: column.get("type", "string")
        for column in columns
        if isinstance(column, dict) and isinstance(column.get("name"), str)
    }
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("Invalid cross-field rule.")
        kind = rule.get("kind")
        if kind not in CROSS_RULE_KINDS:
            raise ValueError(
                "Cross-field rule kind must be date_order, compare, "
                "product, required_if, sum_equals, balance, "
                "total_band, row_count_band, group_unique, "
                "group_sum_equals, or group_count_band."
            )
        if rule.get("severity") is not None and rule["severity"] not in SEVERITIES:
            raise ValueError(
                "Cross-field rule severity must be error or warning."
            )
        names = cross_rule_columns(rule)
        for name in names:
            if not isinstance(name, str) or name not in types:
                raise ValueError(
                    f"Cross-field rule references unknown column {name!r}."
                )
        _validate_filter(rule, columns)
        _validate_expected_groups(rule, columns, contract)
        if kind == "date_order":
            left, right = names
            if left == right:
                raise ValueError(
                    "A date order rule needs two different columns."
                )
            for name in names:
                if types[name] != "date":
                    raise ValueError(
                        f"Date order rule needs date columns; "
                        f"{name!r} is {types[name]}."
                    )
        elif kind == "compare":
            left, right = names
            if left == right:
                raise ValueError(
                    "A compare rule needs two different columns."
                )
            if rule.get("op") not in COMPARE_OPS:
                raise ValueError(
                    "Compare rule op must be lte, gte, or eq."
                )
            for name in names:
                if types[name] not in ("integer", "number"):
                    raise ValueError(
                        f"Compare rule needs numeric columns; "
                        f"{name!r} is {types[name]}."
                    )
            _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
        elif kind == "product":
            left, right, result = names
            if result in (left, right):
                raise ValueError(
                    "A product rule result must be a different column "
                    "from its two factors."
                )
            for name in names:
                if types[name] not in ("integer", "number"):
                    raise ValueError(
                        f"Product rule needs numeric columns; "
                        f"{name!r} is {types[name]}."
                    )
            _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
            _validate_tolerance(rule, "relative_tolerance", 1)
        elif kind == "required_if":
            when_column, column = names
            if when_column == column:
                raise ValueError(
                    "A required-if rule needs two different columns."
                )
            value = rule.get("when_value")
            if (
                not isinstance(value, str)
                or not value
                or len(value) > MAX_ALLOWED_VALUE
            ):
                raise ValueError(
                    "Required-if rule needs a trigger value of 1 to "
                    f"{MAX_ALLOWED_VALUE} characters."
                )
            allowed = next(
                (
                    column.get("allowed")
                    for column in columns
                    if isinstance(column, dict)
                    and column.get("name") == when_column
                ),
                None,
            )
            if allowed and value not in allowed:
                raise ValueError(
                    f"Required-if trigger {value!r} is not one of "
                    f"{when_column!r}'s allowed values, so the rule "
                    "could never fire on a clean row."
                )
        elif kind == "sum_equals":
            _require_numeric(
                types,
                [name for name in names
                 if name != rule.get("filter_column")],
                "Sum rule",
            )
            expected = rule.get("expected")
            expected_column = rule.get("expected_column")
            if (expected is None) == (expected_column is None):
                raise ValueError(
                    "A sum rule needs exactly one expected total: a "
                    "number, or a column holding the total."
                )
            if expected is not None:
                _validate_aggregate_value(rule, "expected")
            elif expected_column == rule.get("column"):
                raise ValueError(
                    "A sum rule total column must be a different "
                    "column from the one being summed."
                )
            _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
        elif kind == "balance":
            left, right = rule.get("left"), rule.get("right")
            if left == right:
                raise ValueError(
                    "A balance rule needs two different columns."
                )
            _require_numeric(types, [left, right], "Balance rule")
            _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
        elif kind == "total_band":
            _require_numeric(
                types, [rule.get("column")], "Total band rule"
            )
            _validate_band(rule, "min", "max", "Total band rule")
        elif kind == "row_count_band":
            for key in ("min_rows", "max_rows"):
                value = rule.get(key)
                if value is None:
                    continue
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= MAX_ROWS
                ):
                    raise ValueError(
                        f"Row count rule {key} must be a whole "
                        f"number from 0 to {MAX_ROWS:,}."
                    )
            if rule.get("min_rows") is None and rule.get("max_rows") is None:
                raise ValueError(
                    "A row count rule needs a minimum, a maximum, "
                    "or both."
                )
            if rule.get("min_rows") == 0 and rule.get("max_rows") is None:
                raise ValueError(
                    "A row count minimum of 0 checks nothing; give a "
                    "real minimum or a maximum."
                )
            if (
                rule.get("min_rows") is not None
                and rule.get("max_rows") is not None
                and rule["min_rows"] > rule["max_rows"]
            ):
                raise ValueError(
                    "Row count rule minimum is above its maximum."
                )
        elif kind == "group_unique":
            column, group_by = rule.get("column"), rule.get("group_by")
            if column == group_by:
                raise ValueError(
                    "A group-unique rule needs two different columns."
                )
        elif kind == "group_sum_equals":
            column, group_by = rule.get("column"), rule.get("group_by")
            if column == group_by:
                raise ValueError(
                    "A group sum rule needs two different columns "
                    "for the summed values and the group."
                )
            numeric = [column]
            if rule.get("expected_column") is not None:
                numeric.append(rule["expected_column"])
            _require_numeric(types, numeric, "Group sum rule")
            expected = rule.get("expected")
            expected_column = rule.get("expected_column")
            if (expected is None) == (expected_column is None):
                raise ValueError(
                    "A group sum rule needs exactly one expected "
                    "subtotal: a number every group must reach, or "
                    "a column holding each group's subtotal."
                )
            if expected is not None:
                _validate_aggregate_value(rule, "expected")
            elif expected_column in (column, group_by):
                raise ValueError(
                    "A group sum subtotal column must be different "
                    "from the summed column and the group column."
                )
            _validate_tolerance(rule, "tolerance", MAX_TOLERANCE)
        elif kind == "group_count_band":
            for key in ("min_rows", "max_rows"):
                value = rule.get(key)
                if value is None:
                    continue
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or not 0 <= value <= MAX_ROWS
                ):
                    raise ValueError(
                        f"Group count rule {key} must be a whole "
                        f"number from 0 to {MAX_ROWS:,}."
                    )
            if rule.get("min_rows") is None and rule.get("max_rows") is None:
                raise ValueError(
                    "A group count rule needs a minimum, a maximum, "
                    "or both."
                )
            if rule.get("min_rows") == 0 and rule.get("max_rows") is None:
                raise ValueError(
                    "A group count minimum of 0 checks nothing; "
                    "give a real minimum or a maximum."
                )
            if (
                rule.get("min_rows") is not None
                and rule.get("max_rows") is not None
                and rule["min_rows"] > rule["max_rows"]
            ):
                raise ValueError(
                    "Group count rule minimum is above its maximum."
                )
        marker = json.dumps(
            {
                key: int(value)
                if isinstance(value, float) and value.is_integer()
                else value
                for key, value in rule.items()
            },
            sort_keys=True,
            default=str,
        )
        if marker in seen:
            raise ValueError("The same cross-field rule is listed twice.")
        seen.add(marker)


def describe_cross_rule(rule, contract=None):
    """One cross-field rule in plain words, for pages and diffs."""
    text = _describe_cross_rule(rule, contract)
    if isinstance(rule, dict) and rule.get("severity") == "warning":
        text += " (warning)"
    return text


def _describe_cross_rule(rule, contract=None):
    kind = rule.get("kind")
    if kind == "date_order":
        return f"{rule.get('left')} on or before {rule.get('right')}"
    if kind == "compare":
        words = {
            "lte": "at most",
            "gte": "at least",
            "eq": "equal to",
        }.get(rule.get("op"), rule.get("op"))
        text = f"{rule.get('left')} {words} {rule.get('right')}"
        if rule.get("tolerance"):
            text += f" (tolerance {rule['tolerance']:g})"
        return text
    if kind == "product":
        text = (
            f"{rule.get('left')} x {rule.get('right')} "
            f"equals {rule.get('result')}"
        )
        parts = []
        if rule.get("tolerance"):
            parts.append(f"tolerance {rule['tolerance']:g}")
        if rule.get("relative_tolerance"):
            parts.append(
                f"relative tolerance {rule['relative_tolerance']:g}"
            )
        if parts:
            text += f" ({', '.join(parts)})"
        return text
    if kind == "required_if":
        return (
            f"{rule.get('column')} required when "
            f"{rule.get('when_column')} is {rule.get('when_value')!r}"
        )
    if kind == "sum_equals":
        if rule.get("expected_column") is not None:
            text = (
                f"{rule.get('column')} sums to the "
                f"{rule.get('expected_column')} total"
            )
        else:
            text = (
                f"{rule.get('column')} sums to "
                f"{_show_rule_number(rule.get('expected'))}"
            )
        text += _filter_words(rule)
        if rule.get("tolerance"):
            text += f" (tolerance {rule['tolerance']:g})"
        return text
    if kind == "balance":
        text = f"{rule.get('left')} and {rule.get('right')} sums balance"
        text += _filter_words(rule)
        if rule.get("tolerance"):
            text += f" (tolerance {rule['tolerance']:g})"
        return text
    if kind == "total_band":
        return (
            f"{rule.get('column')} total "
            f"{_band_words(rule.get('min'), rule.get('max'))}"
            f"{_filter_words(rule)}"
        )
    if kind == "row_count_band":
        return (
            "row count "
            f"{_band_words(rule.get('min_rows'), rule.get('max_rows'))}"
        )
    if kind == "group_unique":
        return (
            f"{rule.get('column')} unique within "
            f"{rule.get('group_by')}"
            f"{_filter_words(rule)}{_expected_group_words(rule, contract)}"
        )
    if kind == "group_sum_equals":
        if rule.get("expected_column") is not None:
            text = (
                f"{rule.get('column')} sums to the "
                f"{rule.get('expected_column')} subtotal within "
                f"each {rule.get('group_by')}"
            )
        else:
            text = (
                f"{rule.get('column')} sums to "
                f"{_show_rule_number(rule.get('expected'))} within "
                f"each {rule.get('group_by')}"
            )
        text += _filter_words(rule)
        text += _expected_group_words(rule, contract)
        if rule.get("tolerance"):
            text += f" (tolerance {rule['tolerance']:g})"
        return text
    if kind == "group_count_band":
        return (
            f"rows per {rule.get('group_by')} "
            f"{_band_words(rule.get('min_rows'), rule.get('max_rows'))}"
            f"{_filter_words(rule)}{_expected_group_words(rule, contract)}"
        )
    return "cross-field rule"


def _filter_words(rule):
    """Plain words for a rule's row filter, or empty when unfiltered."""
    column = rule.get("filter_column")
    values = rule.get("filter_values") or []
    if column is None or not values:
        return ""
    if len(values) == 1:
        return f" counting only rows where {column} is {values[0]!r}"
    shown = ", ".join(repr(value) for value in values)
    return f" counting only rows where {column} is one of {shown}"


def _expected_group_words(rule, contract=None):
    """Plain words for a rule's expected groups, or empty.

    A named-list reference is described by name (and size, when the
    contract is at hand) so a diff shows which shared list governs
    the rule; the list contents diff separately by value.
    """
    list_name = rule.get("expected_list")
    if list_name:
        values = expected_group_values(contract, rule)
        size = f" ({len(values)} groups)" if values else ""
        text = (
            f"; expects {rule.get('group_by')} from the "
            f"{list_name!r} list{size} every delivery"
        )
        if rule.get("strict_groups"):
            text += "; unlisted groups flag"
        return text
    expected = rule.get("expected_groups") or []
    if not expected:
        return ""
    shown = ", ".join(repr(value) for value in expected[:5])
    if len(expected) > 5:
        shown += f", and {len(expected) - 5} more"
    text = f"; expects {rule.get('group_by')} {shown} every delivery"
    if rule.get("strict_groups"):
        text += "; unlisted groups flag"
    return text


def _show_rule_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    return format(value, ".15g")


def _band_words(low, high):
    if low is not None and high is not None:
        return (
            f"between {_show_rule_number(low)} and "
            f"{_show_rule_number(high)}"
        )
    if low is not None:
        return f"at least {_show_rule_number(low)}"
    return f"at most {_show_rule_number(high)}"


def csv_records(text, delimiter=","):
    """Yield the header and numbered data records using DictReader semantics."""
    if text is None:
        return
    if len(text) > MAX_TEXT:
        raise ValueError(f"CSV can have up to {MAX_TEXT:,} text characters.")
    if not text.strip():
        return
    width = cells = chars = rows = 0
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
    for scanned, raw in enumerate(reader, 1):
        if scanned > MAX_SCANNED_ROWS:
            raise ValueError(f"CSV can have up to {MAX_SCANNED_ROWS:,} scanned rows, including the header and blank rows.")
        if len(raw) > MAX_RAW_WIDTH:
            raise ValueError(f"A raw CSV row can have up to {MAX_RAW_WIDTH:,} fields.")
        for value in raw:
            if len(value) > MAX_CELL:
                raise ValueError(f"A CSV cell can have up to {MAX_CELL:,} characters.")
            chars += len(value)
        if chars > MAX_TEXT:
            raise ValueError(f"CSV can have up to {MAX_TEXT:,} characters of cell text.")
        if scanned == 1:
            width = len(raw)
            if width > MAX_HEADER:
                raise ValueError(f"CSV can have up to {MAX_HEADER} header columns.")
            header = [name.strip() for name in raw]
            if len(set(header)) != width:
                raise ValueError("duplicate column names in CSV header")
            if any(
                re.search(r"[\u202a-\u202e\u2066-\u2069\ufeff]", name)
                for name in header
            ):
                raise ValueError(
                    "A CSV header contains invisible direction-control "
                    "characters; remove them and try again."
                )
            yield header
        elif raw:
            rows += 1
            cells += max(width, len(raw))
            if rows > MAX_ROWS:
                raise ValueError(f"CSV can have up to {MAX_ROWS:,} data rows.")
            if cells > MAX_CELLS:
                raise ValueError(f"CSV can have up to {MAX_CELLS:,} cells, including missing and extra fields.")
            yield raw


def parse_csv_text(text: str) -> list[dict]:
    records = csv_records(text)
    header = next(records, [])
    width = len(header)
    rows = []
    for raw in records:
        row = dict(zip(header, raw))
        for name in header[len(raw):]:
            row[name] = ""
        if len(raw) > width:
            row[None] = raw[width:]
        rows.append(row)
    return rows


def decode_text_bytes(data):
    """Decode a delivered text file. Returns (text, encoding label).

    Excel and European client exports arrive as UTF-16 with a BOM,
    UTF-8 with or without a BOM, or Windows-1252 (smart quotes and
    accented names). UTF-8 is tried strictly first; Windows-1252 is
    the fallback only when UTF-8 fails, and its undefined bytes still
    refuse. Binary garbage is refused with a plain error instead of
    being decoded into mojibake that would validate as data.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            raise ValueError(
                "That file does not look like text. Save it as UTF-8 "
                "or UTF-16 CSV and try again."
            ) from None
        label = "UTF-16"
    else:
        try:
            text = data.decode("utf-8-sig")
            label = "UTF-8"
        except UnicodeDecodeError:
            try:
                text = data.decode("cp1252")
                # A fallback guess: other single-byte encodings
                # decode to plausible mojibake, so say assumed.
                label = "Windows-1252 (assumed)"
            except UnicodeDecodeError:
                raise ValueError(
                    "Could not read the file's text encoding. "
                    "Save it as UTF-8 CSV and try again."
                ) from None
    # NUL and other controls (tab and line breaks aside) anywhere in
    # the file mean this is not a text delivery, whatever it decoded
    # as. The scan covers the full text; a clean header must not
    # smuggle binary past it.
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ValueError(
            "That file does not look like text. Save it as UTF-8 "
            "or UTF-16 CSV and try again."
        )
    return text, label


def sniff_delimiter(text):
    """Pick the delimiter the header line actually uses.

    Each candidate parses the first lines quote-aware; the winner has
    more than one header field and consistent field counts across
    rows. Comma wins ties and single-column files, so a comma file
    whose values contain semicolons or tabs stays comma. A declared
    CSV content type never forces comma: the header decides.
    """
    if not text.strip():
        return ","
    # Records, not physical lines: a quoted field with embedded
    # newlines is one record. The sample is bounded; header evidence
    # lives at the top of the file.
    sample = text.lstrip("\ufeff")[:262_144]
    best, best_score = ",", None
    for delimiter in DELIMITERS:
        try:
            counts = []
            for row in csv.reader(io.StringIO(sample), delimiter=delimiter):
                if row:
                    counts.append(len(row))
                if len(counts) >= 20:
                    break
        except csv.Error:
            continue
        if not counts or counts[0] < 2:
            continue
        consistent = sum(1 for count in counts if count == counts[0])
        # Header width first, then row consistency; comma is tried
        # first and only a strictly better score replaces it.
        score = (consistent, counts[0])
        if best_score is None or score > best_score:
            best, best_score = delimiter, score
    return best


# European decimal-comma numbers in semicolon files: 1234,56 and
# 1.234.567,89 (dots group thousands). Plain integers and dot-decimal
# values are left alone, and comma files never get this treatment:
# there a comma is the delimiter, so guessing would corrupt data.
_DECIMAL_COMMA = re.compile(r"^-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d+$")


_PLAIN_NUMBER = re.compile(r"^-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")


def decimal_comma_columns(header, records):
    """Indexes of columns that are unambiguously numeric with decimal
    commas: every filled cell is number-shaped and at least one uses
    a decimal comma. Used when no contract declares column types, so
    a text column that merely contains a value like 1,50 among words
    is never rewritten."""
    indexes = []
    for index in range(len(header)):
        filled = [r[index].strip() for r in records if index < len(r) and r[index].strip()]
        if filled and any(_DECIMAL_COMMA.match(v) for v in filled) and all(
            _DECIMAL_COMMA.match(v) or _PLAIN_NUMBER.match(v) for v in filled
        ):
            indexes.append(index)
    return indexes


def normalize_decimal_commas(records, indexes=None):
    """Rewrite decimal-comma cells to decimal points in place.

    Only the given column indexes are touched (all columns when None,
    for direct callers that already scoped the records). Headers are
    never passed here. Returns how many cells changed, for
    source-info disclosure.
    """
    changed = 0
    for record in records:
        targets = range(len(record)) if indexes is None else indexes
        for index in targets:
            if index >= len(record):
                continue
            stripped = record[index].strip()
            if _DECIMAL_COMMA.match(stripped):
                record[index] = stripped.replace(".", "").replace(",", ".")
                changed += 1
    return changed


def parse_delimited_text(text, delimiter=None, numeric_columns=None):
    """Parse delivered delimited text under the shared caps.

    Returns (header, row dicts, stored_text, info) where stored_text
    is the normalized comma-CSV form kept for re-checks and downloads
    (the original text when it already is comma CSV), and info is a
    plain source description such as "semicolon-delimited, decimal
    commas normalized to decimal points".
    """
    if delimiter is None:
        delimiter = sniff_delimiter(text or "")
    records = list(csv_records(text, delimiter=delimiter))
    if not records:
        return [], [], text or "", f"{DELIMITERS[delimiter]}-delimited"
    header, raw_rows = records[0], records[1:]
    decimal_commas = 0
    if delimiter == ";":
        # With a contract, only its numeric columns normalize, so a
        # declared string column keeps 1,50 exactly as sent. Without
        # one, only unambiguously numeric columns do.
        if numeric_columns is not None:
            indexes = [
                i for i, name in enumerate(header) if name in numeric_columns
            ]
        else:
            indexes = decimal_comma_columns(header, raw_rows)
        decimal_commas = normalize_decimal_commas(raw_rows, indexes)
    rows = []
    width = len(header)
    for raw in raw_rows:
        row = dict(zip(header, raw))
        for name in header[len(raw):]:
            row[name] = ""
        if len(raw) > width:
            row[None] = raw[width:]
        rows.append(row)
    info = f"{DELIMITERS[delimiter]}-delimited"
    if decimal_commas:
        info += ", decimal commas normalized to decimal points"
        stored = None
    elif delimiter != ",":
        stored = None
    else:
        stored = text
    if stored is None:
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(raw_rows)
        stored = output.getvalue()
    return header, rows, stored, info


def is_xlsx_bytes(data) -> bool:
    """Zip local-file magic. Content sniffing only; the workbook itself is
    still fully validated by the parser before anything is stored."""
    return bool(data) and data[:4] == b"PK\x03\x04"


def check_xlsx_zip(data):
    """Decompress every entry with a real byte budget; declared sizes in
    the zip directory can lie."""
    too_big = ValueError("That workbook expands too large to check safely.")
    budget = XLSX_MAX_UNCOMPRESSED
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > XLSX_MAX_ENTRIES:
                raise too_big
            for info in infos:
                with zf.open(info) as f:
                    while chunk := f.read(min(1 << 20, budget + 1)):
                        budget -= len(chunk)
                        if budget < 0:
                            raise too_big
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 - bad CRC, encryption, odd compression
        raise ValueError("That file is not a valid XLSX workbook.") from None


@contextmanager
def xlsx_sheet(data):
    """Yield (sheet title, raw value rows) for the first sheet only.

    Read-only and data-only: formula cells yield their cached value (or
    None when the file carries none), formulas are never evaluated, and
    macros are never executed. The declared dimension range is ignored so
    rows follow the real cells; callers bound them with their own caps.
    """
    import openpyxl  # only needed for XLSX uploads

    check_xlsx_zip(data)
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        ws.reset_dimensions()
    except Exception:  # noqa: BLE001 - any parser failure is a bad upload
        raise ValueError("That file is not a valid XLSX workbook.") from None

    def rows():
        # Malformed sheet XML surfaces during iteration, and openpyxl
        # raises ValueError for it; convert here so callers' own cap
        # errors (also ValueErrors, raised while consuming) stay intact.
        deadline = time.monotonic() + XLSX_PARSE_DEADLINE
        try:
            for index, row in enumerate(ws.iter_rows(values_only=True)):
                if index % 512 == 511 and time.monotonic() > deadline:
                    raise TimeoutError
                yield row
        except TimeoutError:
            raise ValueError(
                "That XLSX file took too long to read. Split it into "
                "smaller files or save it as CSV and try again."
            ) from None
        except Exception:  # noqa: BLE001
            raise ValueError("That file is not a valid XLSX workbook.") from None

    try:
        yield ws.title, rows()
    finally:
        wb.close()


def xlsx_cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime.datetime, datetime.date)):
        # Excel serial dates arrive here as real dates when the cell
        # carries a date format; normalize to ISO text.
        return value.strftime("%Y-%m-%d")
    if isinstance(value, datetime.time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip().strip("\ufeff")


def parse_xlsx_bytes(data):
    """Parse the first sheet into (header, row dicts) under the same caps
    as authenticated CSV. Blank rows are skipped and trailing blank header
    cells are trimmed, matching how spreadsheets are usually saved; a
    value beyond the header width is an error, never silently dropped."""
    header = None
    rows = []
    chars = cells = 0
    with xlsx_sheet(data) as (_title, raw_rows):
        for scanned, raw in enumerate(raw_rows, 1):
            if scanned > MAX_SCANNED_ROWS:
                raise ValueError(
                    f"XLSX can have up to {MAX_SCANNED_ROWS:,} scanned rows, "
                    "including the header and blank rows."
                )
            if len(raw) > MAX_RAW_WIDTH:
                raise ValueError(
                    f"A raw XLSX row can have up to {MAX_RAW_WIDTH:,} fields."
                )
            values = [xlsx_cell_text(v) for v in raw]
            for value in values:
                if len(value) > MAX_CELL:
                    raise ValueError(
                        f"An XLSX cell can have up to {MAX_CELL:,} characters."
                    )
                if "\x00" in value:
                    raise ValueError("An XLSX cell contains a NUL character.")
                chars += len(value)
            if chars > MAX_TEXT:
                raise ValueError(
                    f"XLSX can have up to {MAX_TEXT:,} characters of cell text."
                )
            if header is None:
                while values and not values[-1]:
                    values.pop()
                if not values:
                    continue
                if len(values) > MAX_HEADER:
                    raise ValueError(
                        f"XLSX can have up to {MAX_HEADER} header columns."
                    )
                if "" in values:
                    raise ValueError(
                        f"Column {values.index('') + 1} has no header name."
                    )
                if len(set(values)) != len(values):
                    raise ValueError("duplicate column names in XLSX header")
                header = values
                continue
            if not any(values):
                continue
            if len(rows) >= MAX_ROWS:
                raise ValueError(f"XLSX can have up to {MAX_ROWS:,} data rows.")
            width = len(header)
            if any(values[width:]):
                last = max(i for i, v in enumerate(values) if v) + 1
                raise ValueError(
                    f"Data row {len(rows) + 1} has {last} fields but the "
                    f"header has {width}. Add header names for the extra "
                    "values or remove them."
                )
            cells += width
            if cells > MAX_CELLS:
                raise ValueError(
                    f"XLSX can have up to {MAX_CELLS:,} cells, including "
                    "missing fields."
                )
            padded = (values + [""] * width)[:width]
            rows.append(dict(zip(header, padded)))
    if header is None:
        raise ValueError("That XLSX file is empty (first sheet).")
    return header, rows


def _json_text(data):
    """Decode JSON bytes as UTF-8 (BOM tolerated) or raise ValueError."""
    if b"\x00" in data[:4096]:
        raise ValueError("That file does not look like JSON text.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("JSON must be UTF-8 text.") from None


def sniff_json_kind(data):
    """Content sniff: "json" for an array of objects, "ndjson" for one
    JSON object per line, else None. Cheap structural check only; the
    parser still validates every row and cap. A CSV whose first line is
    a JSON object would sniff as NDJSON, the same content-decides rule
    XLSX magic bytes already follow."""
    try:
        text = _json_text(data)
    except ValueError:
        return None
    stripped = text.lstrip()
    if stripped.startswith("["):
        return "json"
    if stripped.startswith("{"):
        first = next((line for line in text.splitlines() if line.strip()), "")
        if len(first) > JSON_PRECHECK_MIN_BYTES:
            # Never materialize a huge first line just to sniff it; the
            # parser's key pre-scan refuses oversize objects fast and
            # validates the rest.
            return "ndjson"
        try:
            value = json.loads(first)
        except (ValueError, RecursionError):
            return None
        if isinstance(value, dict):
            return "ndjson"
    return None


_JSON_TOKEN_RE = re.compile(rb'"(?:\\.|[^"\\])*"|[{}[\]:]')


def _json_exact_key_scan(data, label, max_total_keys, max_scanned):
    """Exact key/object counts over structural tokens, early exit.

    String contents are skipped by the token pattern, so braces and
    colons inside cell text never count. Colons are attributed to the
    innermost enclosing object, which is where valid JSON puts them.
    Malformed structure stops the scan without refusing; the decoder
    produces the real error for those files."""
    stack = []
    total_keys = 0
    objects = 0
    for match in _JSON_TOKEN_RE.finditer(data):
        token = match.group()[:1]
        if token == b'"':
            continue
        if token == b"{":
            objects += 1
            if objects > max_scanned:
                raise ValueError(
                    f"{label} can have up to {max_scanned:,} scanned rows."
                )
            stack.append(0)
        elif token == b"[":
            stack.append(-1)
        elif token == b"}" or token == b"]":
            if not stack:
                return
            stack.pop()
        else:  # colon: one key in the innermost object
            total_keys += 1
            if total_keys > max_total_keys:
                raise ValueError(
                    f"{label} can have up to {max_total_keys:,} keys."
                )
            if stack and stack[-1] >= 0:
                stack[-1] += 1
                if stack[-1] > MAX_RAW_WIDTH:
                    raise ValueError(
                        f"A JSON object can have up to "
                        f"{MAX_RAW_WIDTH:,} keys."
                    )


def _json_key_precheck(data, label, max_total_keys, max_scanned):
    """Refuse key-count abuse before the decoder materializes it.

    Cheap C-speed counts decide whether the exact token scan is
    needed at all, so ordinary files (including a cap-size grid)
    never pay for it. The fast counts can overcount when cell text
    contains key-like patterns; that only triggers the exact scan,
    which is the sole refuser. They can undercount when colons are
    spaced, so structural segment length is a trigger too: one giant
    object has no row boundary for hundreds of kilobytes."""
    if len(data) <= JSON_PRECHECK_MIN_BYTES:
        return
    trigger = data.count(b'":') > max_total_keys
    if not trigger and data.count(b"{") > max_scanned:
        trigger = True
    if not trigger:
        for chunk in data.split(b"}"):
            if len(chunk) > 4096 and chunk.count(b'":') > MAX_RAW_WIDTH:
                trigger = True
                break
            if (
                len(chunk) > JSON_SEGMENT_TRIGGER
                and chunk.count(b":") > MAX_RAW_WIDTH
            ):
                trigger = True
                break
    if not trigger:
        for segment in data.split(b"{"):
            if (
                len(segment) > JSON_SEGMENT_TRIGGER
                and segment.count(b":") > MAX_RAW_WIDTH
            ):
                trigger = True
                break
    if trigger:
        _json_exact_key_scan(data, label, max_total_keys, max_scanned)


def _json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate key {key!r} in a JSON object.")
        obj[key] = value
    return obj


def _json_constant(name):
    raise ValueError(f"JSON value {name} is not allowed; use null for missing.")


def json_cell_text(value, row_no, column) -> str:
    """Flat JSON value to cell text. Nested objects/arrays are refused:
    a contract column is one value, and silently stringifying structure
    would hide a shape change in the delivery."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if value.bit_length() > 333:
            raise ValueError(
                f"Row {row_no} column {column!r} holds a number too large "
                "to check."
            )
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(
                f"Row {row_no} column {column!r} holds a non-finite number."
            )
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError(
                f"Row {row_no} column {column!r} contains a NUL character."
            )
        return value
    raise ValueError(
        f"Row {row_no} column {column!r} holds a nested "
        f"{'object' if isinstance(value, dict) else 'array'}; only flat "
        "values (text, number, boolean, null) can be checked."
    )


def parse_json_bytes(
    data,
    *,
    max_rows=MAX_ROWS,
    max_scanned=MAX_SCANNED_ROWS,
    max_header=MAX_HEADER,
    max_cells=MAX_CELLS,
    max_text=MAX_TEXT,
):
    """Parse a JSON array of flat objects, or NDJSON (one flat object
    per line), into (header, row dicts, kind) under the same caps as
    authenticated CSV. Keys become columns in first-seen order; a key
    missing from a row is a missing value, like a short CSV row.

    Parsing is incremental (one array element / one line at a time) so
    row, cell, and text caps trip before a 5 MB body of tiny objects
    can materialize into hundreds of thousands of dicts."""
    kind = sniff_json_kind(data)
    if kind is None:
        raise ValueError(
            "That file is not valid JSON. Send a JSON array of objects "
            "or NDJSON (one object per line)."
        )
    label = "JSON" if kind == "json" else "NDJSON"
    text = _json_text(data)
    if len(text) > max_text + 1_000_000:
        # Cell text is capped below; this only bounds decode work. The
        # 5 MB body cap at every entry point is the real bound.
        raise ValueError(f"{label} file is too large to check.")
    # Total keys in an accepted file cannot exceed its cell budget;
    # the slack keeps a cap-size grid from triggering the exact scan.
    key_budget = max_cells if max_cells is not None else max_rows * max_header
    _json_key_precheck(
        data, label, key_budget + MAX_RAW_WIDTH, max_scanned
    )
    decoder = json.JSONDecoder(
        object_pairs_hook=_json_object, parse_constant=_json_constant
    )
    deadline = time.monotonic() + JSON_PARSE_DEADLINE

    def objects():
        if kind == "ndjson":
            scanned = 0
            for line in text.splitlines():
                scanned += 1
                if scanned > max_scanned:
                    raise ValueError(
                        f"NDJSON can have up to {max_scanned:,} scanned "
                        "lines, including blank lines."
                    )
                if not line.strip():
                    continue
                try:
                    value = decoder.decode(line)
                except ValueError as exc:
                    if isinstance(exc, json.JSONDecodeError):
                        raise ValueError(
                            f"Line {scanned} is not valid JSON: {exc.msg}."
                        ) from None
                    if "digits" in str(exc):
                        raise ValueError(
                            f"Line {scanned} holds a number too large "
                            "to check."
                        ) from None
                    raise
                except RecursionError:
                    raise ValueError(
                        f"Line {scanned} is nested too deeply to check."
                    ) from None
                yield value
            return
        # JSON array, decoded one element at a time.
        idx = text.index("[") + 1
        end = len(text)
        scanned = 0
        while True:
            while idx < end and text[idx] in " \t\r\n":
                idx += 1
            if idx < end and text[idx] == "]":
                idx += 1
                break
            if scanned:
                if idx >= end or text[idx] != ",":
                    raise ValueError("That file is not a valid JSON array.")
                idx += 1
                while idx < end and text[idx] in " \t\r\n":
                    idx += 1
            scanned += 1
            if scanned > max_scanned:
                raise ValueError(
                    f"JSON can have up to {max_scanned:,} scanned rows."
                )
            try:
                value, idx = decoder.raw_decode(text, idx)
            except ValueError as exc:
                if isinstance(exc, json.JSONDecodeError):
                    raise ValueError(
                        f"That file is not valid JSON: {exc.msg}."
                    ) from None
                if "digits" in str(exc):
                    raise ValueError(
                        "That JSON file holds a number too large to check."
                    ) from None
                raise
            except RecursionError:
                raise ValueError(
                    "That JSON file is nested too deeply to check."
                ) from None
            yield value
        if text[idx:].strip():
            raise ValueError("Unexpected content after the JSON array.")

    header = []
    seen = set()
    rows = []
    chars = 0
    for row_no, obj in enumerate(objects(), 1):
        if row_no % 512 == 0 and time.monotonic() > deadline:
            raise ValueError(
                f"That {label} file took too long to read. Split it "
                "into smaller files and try again."
            )
        if not isinstance(obj, dict):
            raise ValueError(
                f"Row {row_no} is not a JSON object; every row must be "
                "one flat object."
            )
        if len(obj) > MAX_RAW_WIDTH:
            raise ValueError(
                f"A JSON object can have up to {MAX_RAW_WIDTH:,} keys."
            )
        if len(rows) >= max_rows:
            raise ValueError(f"{label} can have up to {max_rows:,} data rows.")
        row = {}
        for key, value in obj.items():
            name = key.strip()
            if not name:
                raise ValueError(f"Row {row_no} has a key with no name.")
            if name not in seen:
                if len(header) >= max_header:
                    raise ValueError(
                        f"{label} can have up to {max_header} columns."
                    )
                seen.add(name)
                header.append(name)
                chars += len(name)
            if name in row:
                raise ValueError(
                    f"Row {row_no} repeats column {name!r} after trimming "
                    "key whitespace."
                )
            cell = json_cell_text(value, row_no, name)
            if len(cell) > MAX_CELL:
                raise ValueError(
                    f"A {label} cell can have up to {MAX_CELL:,} characters."
                )
            chars += len(cell)
            row[name] = cell
        if chars > max_text:
            raise ValueError(
                f"{label} can have up to {max_text:,} characters of cell text."
            )
        # Final cell count is rows x final header width; checking the
        # running product trips the cap before millions of dict entries
        # materialize from a body of tiny objects.
        if max_cells is not None and (len(rows) + 1) * len(header) > max_cells:
            raise ValueError(
                f"{label} can have up to {max_cells:,} cells, including "
                "missing fields."
            )
        rows.append(row)
    if not header:
        raise ValueError(f"That {label} file has no columns.")
    for row in rows:
        for name in header:
            row.setdefault(name, "")
    return header, rows, kind


def table_to_csv_text(header, rows) -> str:
    """The stored source form of a parsed table. XLSX and JSON runs keep
    this CSV text (not the original file), so re-checks, quotas,
    retention, and the clean/problem downloads behave exactly like a
    CSV run."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([row.get(name, "") for name in header])
    return output.getvalue()


def resolve_columns(header, contract):
    """Map each contract column to the header name it arrived under.

    Returns (resolved, conflicts): resolved is {column name: arrived
    header name or None when absent}; conflicts is [(column name,
    [present names])] when the canonical name and an alias (or two
    aliases) are all present, which is ambiguous and reported as an
    error by validate(). Matching is exact and case-sensitive, the
    same rule contract column names have always used; parsers strip
    header whitespace before this point. The canonical name wins for
    value checks when a conflict exists, so results stay deterministic.
    """
    present = set(header or ())
    resolved = {}
    conflicts = []
    for col in (contract or {}).get("columns", []):
        name = col.get("name")
        if not name:
            continue
        candidates = [name, *(col.get("aliases") or [])]
        arrived = [candidate for candidate in candidates if candidate in present]
        if len(arrived) > 1:
            conflicts.append((name, arrived))
        resolved[name] = arrived[0] if arrived else None
    return resolved, conflicts


def content_hash(text) -> str:
    """SHA-256 of a delivery's normalized content, for duplicate flags.

    The hashed form is the canonical CSV serialization of the stored
    source text: header names stripped, blank rows dropped, minimal
    quoting, LF line endings, one trailing newline per row. XLSX and
    JSON deliveries are stored as normalized CSV text already, so the
    same table sent as CSV, XLSX, or JSON hashes identically. Row and
    column order and exact cell text matter; filename, format, quoting
    style, and line-ending style do not.
    """
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    for record in csv_records(text or ""):
        writer.writerow(record)
    return hashlib.sha256(output.getvalue().encode("utf-8")).hexdigest()


def _summary_groups(run):
    # Diff identity ignores the acknowledged flag: a warning group
    # that becomes acknowledged (or reactivates) is the same group
    # persisting, not one resolved type plus one new type.
    groups = {}
    for group in run.get("violations_summary") or []:
        key = (
            group.get("column"),
            group.get("rule"),
            group.get("severity") or "error",
        )
        groups[key] = groups.get(key, 0) + group.get("count", 0)
    return groups


def run_diff(current, previous):
    """What changed versus the previous completed run of the same dataset.

    Computed from stored exact aggregates only (score, row count, exact
    violation totals and per-column/rule counts), never from the capped
    violation list, so truncation cannot skew it. Returns None when there
    is no previous run to compare against.
    """
    if not previous:
        return None
    now_groups = _summary_groups(current)
    before_groups = _summary_groups(previous)
    def type_entry(key, count):
        column, rule, severity = key
        return {
            "column": column,
            "rule": rule,
            "severity": severity,
            "count": count,
        }

    new_types = [
        type_entry(key, count)
        for key, count in now_groups.items()
        if key not in before_groups
    ]
    resolved_types = [
        type_entry(key, count)
        for key, count in before_groups.items()
        if key not in now_groups
    ]
    new_types.sort(key=lambda item: (-item["count"], item["column"] or "", item["rule"]))
    resolved_types.sort(
        key=lambda item: (-item["count"], item["column"] or "", item["rule"])
    )
    now_columns = Counter()
    for (column, _rule, _severity), count in now_groups.items():
        now_columns[column] += count
    before_columns = Counter()
    for (column, _rule, _severity), count in before_groups.items():
        before_columns[column] += count
    column_changes = [
        {
            "column": column,
            "before": before_columns.get(column, 0),
            "after": now_columns.get(column, 0),
            "delta": now_columns.get(column, 0) - before_columns.get(column, 0),
        }
        for column in set(now_columns) | set(before_columns)
    ]
    column_changes = [change for change in column_changes if change["delta"]]
    column_changes.sort(
        key=lambda change: (-abs(change["delta"]), change["column"] or "")
    )
    return {
        "previous_run_id": previous.get("id"),
        "previous_created_at": previous.get("created_at"),
        "score_delta": round(current["score"] - previous["score"], 1),
        "total_rows_delta": current["total_rows"] - previous["total_rows"],
        "violations_total_delta": (
            current["violations_total"] - previous["violations_total"]
        ),
        "new_violation_types": new_types,
        "resolved_violation_types": resolved_types,
        "column_changes": column_changes[:5],
    }


def validate_rows(rows, contract, present=None):
    if present is None:
        present = sum(col["name"] in rows[0] for col in contract.get("columns", [])) if rows else 0
    if len(rows) > MAX_ROWS or len(rows) * present > MAX_CELLS:
        raise ValueError(f"Data exceeds the {MAX_ROWS:,} row or {MAX_CELLS:,} checked cell limit.")
    cells = chars = 0
    for row in rows:
        if len(row) > MAX_HEADER + 1:
            raise ValueError(f"Data can have up to {MAX_HEADER} columns.")
        cells += len(row)
        for key, value in row.items():
            values = value if key is None and isinstance(value, list) else (value,)
            if key is None:
                cells += len(values) - 1
            for item in values:
                if not isinstance(item, str) or len(item) > MAX_CELL:
                    raise ValueError(f"A data cell must be text up to {MAX_CELL:,} characters.")
                chars += len(item)
        if cells > MAX_CELLS or chars > MAX_TEXT:
            raise ValueError("Data exceeds the cell count or cell text limit.")


class ViolationCounts:
    """Exact violation aggregates, split by severity.

    Errors and warnings are counted separately. Only error rows are
    bad rows; a row whose only problems are warnings stays in the
    clean export and is listed under warning_rows instead.
    Acknowledged warnings (the owner has accepted that warning group
    for now) are still listed and grouped, marked acknowledged, but
    they are not part of the warnings count that drives badges,
    alerts, digest totals, or the score: they weigh zero. The
    acknowledged count is reported separately so the exclusion is
    always disclosed next to the numbers it affects.
    """

    def __init__(self, acknowledged=None):
        # Optional matcher (column, rule, value, group, group_by)
        # -> bool marking
        # warning violations the owner has acknowledged.
        self._acknowledged_matcher = acknowledged
        self._retained_errors = []
        self._retained_warnings = []
        self._retained_acknowledged = []
        self.groups = Counter()
        self.columns = Counter()
        self.column_warnings = Counter()
        self.column_acknowledged = Counter()
        self.bad_rows = set()
        self.warning_row_counts = Counter()
        self.acknowledged_row_counts = Counter()
        self.total = 0
        self.errors = 0
        self.warnings = 0
        self.acknowledged_warnings = 0

    def append(self, violation):
        row, column, rule = (violation.get(key) for key in ("row", "column", "rule"))
        severity = violation.get("severity")
        if severity not in SEVERITIES:
            severity = "error"
            violation["severity"] = severity
        acknowledged = severity == "warning" and (
            bool(violation.get("acknowledged"))
            or (
                self._acknowledged_matcher is not None
                and self._acknowledged_matcher(
                    column, rule, violation.get("value"),
                    violation.get("group"),
                    violation.get("group_by"),
                    violation.get("rule_fingerprint"),
                    violation.get("deviation"),
                    row,
                    violation.get("expected"),
                )
            )
        )
        if acknowledged:
            violation["acknowledged"] = True
        else:
            violation.pop("acknowledged", None)
        self.total += 1
        self.groups[
            column, rule, severity, acknowledged,
            violation.get("group"), violation.get("group_by"),
        ] += 1
        self.columns[column] += 1
        if acknowledged:
            self.acknowledged_warnings += 1
            self.column_acknowledged[column] += 1
            if row is not None:
                self.acknowledged_row_counts[row] += 1
        elif severity == "warning":
            self.warnings += 1
            self.column_warnings[column] += 1
            if row is not None:
                self.warning_row_counts[row] += 1
        else:
            self.errors += 1
            if row is not None:
                self.bad_rows.add(row)
        retained = (
            self._retained_acknowledged
            if acknowledged
            else self._retained_warnings
            if severity == "warning"
            else self._retained_errors
        )
        if len(retained) < MAX_VIOLATIONS:
            violation["message"] = shorten(violation.get("message"))
            violation["value"] = shorten(violation.get("value"))
            retained.append(violation)

    def reallocate_acknowledged(self, demoted, promoted):
        """Move aggregate-cap credit between acknowledgements.

        The matcher streams in validation order, so the aggregate
        cap first credits whoever validates first. Finalize
        reassigns credit fairly (reviewed volume reserved,
        headroom shared by growth); this moves the exact counts,
        groups, row lists, and retained flags to match. Keys are
        (column, rule, group, group_by, row).
        """
        def move(key, was_acknowledged):
            column, rule, group, group_by, row = key
            old = (column, rule, "warning", was_acknowledged,
                   group, group_by)
            new = (column, rule, "warning", not was_acknowledged,
                   group, group_by)
            self.groups[old] -= 1
            if self.groups[old] <= 0:
                del self.groups[old]
            self.groups[new] += 1
            if was_acknowledged:
                self.acknowledged_warnings -= 1
                self.warnings += 1
                self.column_acknowledged[column] -= 1
                self.column_warnings[column] += 1
                if row is not None:
                    self.acknowledged_row_counts[row] -= 1
                    self.warning_row_counts[row] += 1
                bucket = self._retained_acknowledged
            else:
                self.warnings -= 1
                self.acknowledged_warnings += 1
                self.column_warnings[column] -= 1
                self.column_acknowledged[column] += 1
                if row is not None:
                    self.warning_row_counts[row] -= 1
                    self.acknowledged_row_counts[row] += 1
                bucket = self._retained_warnings
            for violation in bucket:
                if (
                    violation.get("column") == column
                    and violation.get("rule") == rule
                    and violation.get("group") == group
                    and violation.get("group_by") == group_by
                    and violation.get("row") == row
                    and bool(violation.get("acknowledged"))
                    == was_acknowledged
                ):
                    if was_acknowledged:
                        violation.pop("acknowledged", None)
                    else:
                        violation["acknowledged"] = True
                    break

        for key in demoted:
            move(key, True)
        for key in promoted:
            move(key, False)

    @property
    def retained(self):
        # Priority when the shared cap binds: errors first, then
        # unacknowledged warnings, then acknowledged warnings, so
        # neither a warning flood nor an acknowledged group can
        # hide actionable violations from the stored list, the run
        # page, or exports. Counts and groups are full-scan exact
        # regardless of what is retained.
        merged = self._retained_errors[:MAX_VIOLATIONS]
        merged += self._retained_warnings[: MAX_VIOLATIONS - len(merged)]
        merged += self._retained_acknowledged[
            : MAX_VIOLATIONS - len(merged)
        ]
        return merged

    def result(self):
        retained = self.retained
        return {
            "violations": retained,
            "violations_total": self.total,
            "violations_truncated": self.total > len(retained),
            "violations_summary": [
                {
                    "column": column,
                    "rule": rule,
                    "severity": severity,
                    "count": count,
                    **({"acknowledged": True} if acknowledged else {}),
                    **(
                        {"group": group, "group_by": group_by}
                        if group is not None else {}
                    ),
                }
                for (
                    column, rule, severity, acknowledged,
                    group, group_by,
                ), count in self.groups.most_common()
            ],
            "bad_rows": sorted(self.bad_rows),
            "warning_rows": sorted(
                row for row, count
                in self.warning_row_counts.items() if count > 0
            ),
            "acknowledged_warning_rows": sorted(
                row for row, count
                in self.acknowledged_row_counts.items() if count > 0
            ),
        }


def violation_metadata(result):
    """Read exact metadata, with a fallback for pre-migration runs."""
    counts = ViolationCounts()
    for violation in result.get("violations", []):
        counts.append(dict(violation))
    metadata = counts.result()
    metadata.pop("violations")
    metadata["cross_skipped"] = result.get("cross_skipped", 0)
    metadata["cross_filtered"] = result.get("cross_filtered", 0)
    metadata["acknowledgement_excess_warnings"] = result.get(
        "acknowledgement_excess_warnings", 0
    )
    metadata["acknowledgement_excess_detail"] = result.get(
        "acknowledgement_excess_detail", []
    )
    precedence, guards = guard_reason_totals(
        metadata["acknowledgement_excess_detail"]
    )
    metadata["acknowledgement_excess_reasons"] = result.get(
        "acknowledgement_excess_reasons", precedence
    )
    metadata["acknowledgement_guard_reasons"] = result.get(
        "acknowledgement_guard_reasons", guards
    )
    metadata["acknowledgement_refill_credited"] = result.get(
        "acknowledgement_refill_credited", 0
    )
    metadata["acknowledgement_aggregate_excess_warnings"] = (
        result.get("acknowledgement_aggregate_excess_warnings", 0)
    )
    metadata["acknowledgement_deviation_excess_warnings"] = (
        result.get("acknowledgement_deviation_excess_warnings", 0)
    )
    metadata["acknowledgement_aggregate_cap"] = result.get(
        "acknowledgement_aggregate_cap"
    )
    metadata[
        "acknowledgement_aggregate_deviation_excess_warnings"
    ] = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    metadata["acknowledgement_aggregate_deviation_cap"] = (
        result.get("acknowledgement_aggregate_deviation_cap")
    )
    metadata["acknowledgement_provisional_excess_warnings"] = (
        result.get(
            "acknowledgement_provisional_excess_warnings", 0
        )
    )
    if "violations_total" in result:
        metadata["violations_total"] = result["violations_total"]
        metadata["violations_truncated"] = result.get(
            "violations_truncated",
            result["violations_total"] > len(result.get("violations", [])),
        )
        metadata["violations_summary"] = result.get(
            "violations_summary", metadata["violations_summary"]
        )
        metadata["bad_rows"] = result.get("bad_rows", metadata["bad_rows"])
        metadata["warning_rows"] = result.get(
            "warning_rows", metadata["warning_rows"]
        )
        metadata["acknowledged_warning_rows"] = result.get(
            "acknowledged_warning_rows",
            metadata["acknowledged_warning_rows"],
        )
    else:
        metadata["violations_truncated"] = False
    return metadata


def truncation_notice(result):
    return f"Retained {len(result['violations']):,} of {result['violations_total']:,} violations."


_ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_SLASH_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def parse_date(value, date_format=None):
    """Parse a delivered date. Returns (date or None, ambiguous).

    Accepted: ISO YYYY-MM-DD always; slash dates MM/DD/YYYY or
    DD/MM/YYYY when the contract declares mdy or dmy, or when one
    part is over 12 so the order is provable. An undeclared slash
    date with both parts at most 12 is ambiguous: it returns
    (None, True) so validation flags it instead of guessing which
    client convention sent it. A declared iso format accepts ISO
    only.
    """
    if not isinstance(value, str):
        return None, False
    match = _ISO_DATE.fullmatch(value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return datetime.date(year, month, day), False
        except ValueError:
            return None, False
    match = _SLASH_DATE.fullmatch(value)
    if not match or date_format == "iso":
        return None, False
    first, second, year = (int(part) for part in match.groups())
    if date_format == "mdy":
        month, day = first, second
    elif date_format == "dmy":
        day, month = first, second
    elif first > 12 and second <= 12:
        day, month = first, second
    elif second > 12 and first <= 12:
        month, day = first, second
    elif first <= 12 and second <= 12:
        return None, True
    else:
        return None, False
    try:
        return datetime.date(year, month, day), False
    except ValueError:
        return None, False


def type_is_valid(value: str, col_type: str, date_format=None) -> bool:
    if col_type == "string":
        return True
    if col_type == "integer":
        return bool(re.fullmatch(r"-?\d+", value))
    if col_type == "number":
        try:
            return math.isfinite(float(value))
        except ValueError:
            return False
    if col_type == "boolean":
        return value.lower() in {"true", "false", "1", "0", "yes", "no"}
    if col_type == "date":
        return parse_date(value, date_format)[0] is not None
    if col_type == "email":
        return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))
    return True


def _comparable(value: str, col_type: str, date_format=None):
    if col_type == "integer":
        return int(value) if len(value) <= 100 else Decimal(value)
    if col_type == "number":
        return float(value)
    if col_type == "date":
        parsed, _ambiguous = parse_date(value, date_format)
        return parsed.isoformat() if parsed else value
    return value


def _coerce_limit(limit, col_type: str, date_format=None):
    # Compare numeric limits as floats so an integer min of 0.5 stays 0.5;
    # date limits normalize to ISO strings (lexicographic order matches
    # date order), accepting the same formats as delivered values.
    if col_type in ("integer", "number"):
        return float(limit)
    if col_type == "date":
        parsed, _ambiguous = parse_date(str(limit), date_format)
        return parsed.isoformat() if parsed else str(limit)
    return str(limit)


def value_satisfies_column(column, value):
    """True when value passes the column rules other than allowed.

    Used before adding a value to an allowed list, so the contract
    never both allows and forbids the same value through its type,
    range, or pattern rules.
    """
    col_type = column.get("type", "string")
    date_format = column.get("date_format")
    if not type_is_valid(value, col_type, date_format):
        return False
    if col_type in ("integer", "number", "date"):
        comparable = _comparable(value, col_type, date_format)
        minv, maxv = column.get("min"), column.get("max")
        if minv is not None and comparable < _coerce_limit(
            minv, col_type, date_format
        ):
            return False
        if maxv is not None and comparable > _coerce_limit(
            maxv, col_type, date_format
        ):
            return False
    pattern = column.get("pattern")
    if pattern:
        try:
            compiled = redos.compile_pattern(pattern)
            if not redos.safe_fullmatch(compiled, value):
                return False
        except (re.error, redos.PatternUnsafeError, redos.PatternTimeoutError):
            return False
    return True


def _violation(
    row, column, rule, message, value, severity="error",
    group=None, group_by=None, deviation=None, expected=None,
):
    violation = {
        "row": row,
        "column": column,
        "rule": rule,
        "severity": severity,
        "message": message,
        "value": value,
    }
    if group is not None:
        # Grouped-rule violations name their group so the owner
        # can acknowledge one group's warnings without covering
        # every group the rule judges.
        violation["group"] = group
        violation["group_by"] = group_by
    if deviation is not None:
        # Numeric aggregate failures carry how far the delivered
        # total sits from what the rule expects, signed (negative
        # is short, positive is over), as an exact decimal
        # string, so a deviation-bound acknowledgement can tell
        # a cent from a fortune and a shortfall from a surplus.
        # Failures with no
        # numeric distance (a blank or disagreeing total column,
        # a missing group) carry none.
        violation["deviation"] = _show_decimal(deviation)
    if expected is not None:
        # The expected total the deviation is measured from, so a
        # materiality acknowledgement bound (a percentage of
        # expected) can judge the same failure at any scale.
        violation["expected"] = _show_decimal(expected)
    return violation


def _decimal(value):
    """Exact decimal for a type-valid numeric cell, or None.

    Decimal arithmetic keeps money products exact (3 x 0.10 is 0.30,
    not a float approximation), so tolerance means what it says.
    """
    try:
        number = Decimal(value)
    except (ValueError, ArithmeticError):
        return None
    return number if number.is_finite() else None


@contextmanager
def _exact_decimal(*numbers):
    """Decimal arithmetic at full operand precision.

    The default context rounds at 28 significant digits, which would
    make a product of large integers quietly inexact. Precision here
    covers every digit the operands carry (cell caps bound the size).
    """
    digits = sum(len(number.as_tuple().digits) for number in numbers)
    with localcontext() as context:
        context.prec = max(50, digits + 10)
        yield


def _show_decimal(number):
    if not number:
        return "0"
    # normalize() rounds to the context precision (28 by default),
    # which would quietly rewrite a large exact sum; give it room
    # for every digit the number carries.
    with localcontext() as context:
        context.prec = max(50, len(number.as_tuple().digits) + 10)
        return format(number.normalize(), "f")


def _decimal_sum(values):
    """Exact sum of Decimals at full operand precision."""
    if not values:
        return Decimal(0)
    high = max(value.adjusted() for value in values)
    low = min(value.as_tuple().exponent for value in values)
    precision = max(50, high - low + len(str(len(values))) + 2)
    with localcontext() as context:
        context.prec = precision
        return sum(values, Decimal(0))


def _column_total(rows, header, col_type):
    """Sum one numeric column the way a spreadsheet SUM does.

    Blank and type-invalid cells are excluded, never guessed at;
    their own required or type violations already flag them. Returns
    (total, excluded) so the caller can disclose the exclusion
    instead of presenting a partial sum as the whole story.
    """
    values = []
    excluded = 0
    for row in rows:
        value = row.get(header, "")
        number = (
            _decimal(value)
            if value != "" and type_is_valid(value, col_type)
            else None
        )
        if number is None:
            excluded += 1
        else:
            values.append(number)
    return _decimal_sum(values), excluded


def _excluded_note(excluded, column):
    if not excluded:
        return ""
    cells = "cell was" if excluded == 1 else "cells were"
    return (
        f"; {excluded} blank or invalid {column} {cells} "
        "excluded from the sum, so fix or confirm those cells "
        "first and the total may change"
    )


def _filtered_rows(rule, rows, columns, headers):
    """Rows a filtered rule counts, with delivery indexes.

    Returns (matched, filtered, skipped), matched as
    (index, row) pairs. Matching is exact string
    equality on the delivered cell, the same rule required-if
    triggers use. A well-formed cell that does not match is a
    chosen exclusion, counted as filtered and disclosed separately
    from skipped cells. A blank or type-invalid filter cell is
    broken data, not a choice, so it counts as skipped; its own
    required or type violation already flags it. Filtered rows
    are never examined further, so their other cells cannot also
    count as skipped.
    """
    filter_column = rule.get("filter_column")
    if filter_column is None:
        return list(enumerate(rows)), 0, 0
    wanted = set(rule.get("filter_values") or [])
    header = headers[filter_column]
    filter_type = columns[filter_column].get("type", "string")
    filter_format = columns[filter_column].get("date_format")
    matched, filtered, skipped = [], 0, 0
    for index, row in enumerate(rows):
        value = row.get(header, "")
        if value == "" or not type_is_valid(
            value, filter_type, filter_format
        ):
            skipped += 1
        elif value in wanted:
            # Keep the delivery index: a row-blaming rule must
            # name the row in the file, not its filtered position.
            matched.append((index, row))
        else:
            filtered += 1
    return matched, filtered, skipped


def _filter_note(rule, filtered, matched=None):
    if rule.get("filter_column") is None:
        return ""
    if matched == 0:
        return (
            "; no rows matched the filter, so nothing was "
            "counted; check the filter spelling (matching is "
            "exact, including capitalization) or whether this "
            "delivery should contain matching rows"
        )
    rows_word = "row" if filtered == 1 else "rows"
    return (
        f"; only rows matching the filter counted, "
        f"{filtered} {rows_word} did not match"
    )


def _group_rows(rows, header, group_column):
    """Rows bucketed by group value, plus ungroupable row count.

    A blank or type-invalid group cell cannot be attributed to a
    group, so the row is not judged by the group rule; its own
    required or type violation already flags it. Counted as
    skipped so the exclusion is disclosed, never silent.
    """
    groups = {}
    skipped = 0
    for row in rows:
        group = row.get(header, "")
        if group == "" or not type_is_valid(
            group,
            group_column.get("type", "string"),
            group_column.get("date_format"),
        ):
            skipped += 1
            continue
        groups.setdefault(group, []).append(row)
    return groups, skipped


def _report_group_failures(
    failures, violations, kind, severity, group_by=None
):
    """Append one violation per failing group.

    Each failure is (message, value, attributed column, group),
    with optional fifth and sixth elements: the numeric deviation
    and the expected total it is measured from.
    Counts
    stay exact against the per-group check count; the retained
    violation cap bounds the listed rows, with truncation
    disclosed on the result.
    """
    for failure in failures:
        message, value, attributed, group = failure[:4]
        deviation = failure[4] if len(failure) > 4 else None
        expected = failure[5] if len(failure) > 5 else None
        violations.append(
            _violation(
                None, attributed, kind, message, value, severity,
                group=group,
                group_by=group_by if group is not None else None,
                deviation=deviation,
                expected=expected,
            )
        )


def _zero_filter_failure(rule, kind, attributed, violations, severity):
    """Visible failure when a filter matches no rows at all.

    Zero matching rows means the control never ran; balance would
    pass 0 = 0 and a band containing zero would pass, so a dead or
    mistyped filter fails visibly on every filtered kind.
    """
    violations.append(
        _violation(
            None,
            attributed,
            kind,
            "No rows matched the filter "
            f"({rule['filter_column']} is "
            f"{' or '.join(repr(v) for v in rule['filter_values'])}"
            "), so this check could not run; check the filter "
            "spelling (matching is exact, including "
            "capitalization) or whether this delivery should "
            "contain matching rows",
            None,
            severity,
        )
    )


def _expected_group_failures(
    rule, present, filtered, matched, ungroupable=0
):
    """Presence failures for expected and strict-unlisted groups.

    Returns (failures, checks). Each expected group adds one
    presence check, present or missing, so the denominator does
    not shrink when a group vanishes; a listed group with zero
    counted rows is a violation naming the group. In strict mode
    each arrived group outside the list adds one check and one
    violation; present groups are still judged normally by the
    rule itself either way. A rename-transition alias pair (old,
    new) in rule["_group_aliases"] counts as one logical group:
    either name present satisfies presence, neither present is
    one failure naming both.
    """
    expected = rule.get("expected_groups") or []
    if not expected:
        return [], 0
    group_by = rule["group_by"]
    failures = []
    checks = 0
    aliases = {}
    for pair in rule.get("_group_aliases") or []:
        old, new = pair
        if (
            old in expected and new in expected and old != new
            and old not in aliases and new not in aliases
        ):
            aliases[old] = new
            aliases[new] = old
    def satisfied(group):
        return group in present or aliases.get(group) in present
    missing = [group for group in expected if not satisfied(group)]
    unexpected = [group for group in present if group not in set(expected)]
    # A missing group beside a look-alike arrival reads as a rename
    # or typo, not two unrelated facts. Pair them in the message;
    # accepting the rename stays the owner's explicit action.
    renames = pair_group_renames(missing, unexpected)
    counted_pairs = set()
    for group in expected:
        partner = aliases.get(group)
        if partner is not None:
            pair = frozenset((group, partner))
            if pair in counted_pairs:
                continue
            counted_pairs.add(pair)
            checks += 1
            if not satisfied(group):
                message = (
                    f"{group_by} {group!r} or {partner!r} is "
                    "expected in every delivery but no rows for "
                    "either name were counted in this file"
                    f"{_filter_note(rule, filtered, matched)}"
                )
                if group in renames:
                    message += (
                        f"; {renames[group]!r} arrived instead and "
                        "looks like a rename or typo of it"
                    )
                if ungroupable:
                    rows_word = "row" if ungroupable == 1 else "rows"
                    message += (
                        f"; {ungroupable} {rows_word} had a blank or "
                        f"invalid {group_by} and could not be checked"
                    )
                failures.append((message, group, group_by, group))
            continue
        checks += 1
        if group not in present:
            message = (
                f"{group_by} {group!r} is expected in every "
                "delivery but no rows for it were counted in "
                f"this file{_filter_note(rule, filtered, matched)}"
            )
            if group in renames:
                message += (
                    f"; {renames[group]!r} arrived instead and "
                    "looks like a rename or typo of it"
                )
            if ungroupable:
                rows_word = "row" if ungroupable == 1 else "rows"
                message += (
                    f"; {ungroupable} {rows_word} had a blank or "
                    f"invalid {group_by} and could not be checked"
                )
            failures.append((message, group, group_by, group))
    if rule.get("strict_groups"):
        listed = set(expected)
        for group in sorted(present):
            if group not in listed:
                checks += 1
                failures.append((
                    f"{group_by} {group!r} arrived but is not in "
                    "the expected group list",
                    group,
                    group_by,
                    group,
                ))
    return failures, checks


def _evaluate_group_rule(rule, rows, columns, headers, violations, severity):
    """Grouped aggregate: one check per group present in the file.

    group_sum_equals sums a numeric column within each group and
    compares it with a constant every group must reach, or with a
    subtotal column repeating each group's expected sum on its
    rows. A subtotal column that disagrees with itself inside a
    group, or is blank or invalid on every row of the group, fails
    that group visibly instead of skipping it. group_count_band
    judges how many rows each group carries. An optional filter
    counts only matching rows, with the same skipped/filtered
    accounting and zero-match visible failure as whole-file
    aggregates. An expected-group list adds one presence check
    per listed group: a listed group with zero counted rows is a
    violation naming it, and strict mode also flags arrived
    groups outside the list. The check count covers every group
    judged plus every presence check.
    """
    kind = rule["kind"]
    group_by = rule["group_by"]
    attributed = (
        group_by if kind == "group_count_band" else rule["column"]
    )
    matched, filtered, filter_skipped = _filtered_rows(
        rule, rows, columns, headers
    )
    rows = [row for _, row in matched]
    if rule.get("filter_column") is not None and not rows:
        failures, checks = _expected_group_failures(
            rule, set(), filtered, 0
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, filter_skipped, filtered
        _zero_filter_failure(rule, kind, attributed, violations, severity)
        return 1, filter_skipped, filtered
    groups, ungroupable = _group_rows(
        rows, headers[group_by], columns[group_by]
    )
    skipped = ungroupable + filter_skipped
    if not groups:
        # A control that judged nothing must not look like a pass.
        # With an expected list, every listed group is missing and
        # each is named; without one, one check, one failure.
        failures, checks = _expected_group_failures(
            rule, set(), filtered, len(rows), ungroupable
        )
        if failures:
            _report_group_failures(
                failures, violations, kind, severity, group_by
            )
            return checks, skipped, filtered
        violations.append(
            _violation(
                None,
                attributed,
                kind,
                f"No {group_by} groups could be judged, so this "
                "grouped check could not run; every group cell "
                "was blank or invalid, or the file has no rows",
                None,
                severity,
            )
        )
        return 1, skipped, filtered
    failures = []
    if kind == "group_count_band":
        low, high = rule.get("min_rows"), rule.get("max_rows")
        for group in sorted(groups):
            count = len(groups[group])
            if low is not None and count < low:
                failures.append((
                    f"{group_by} {group!r} has {count} "
                    f"{'row' if count == 1 else 'rows'}, below the "
                    f"expected minimum of {low} rows per group",
                    str(count),
                    group_by,
                    group,
                ))
            elif high is not None and count > high:
                failures.append((
                    f"{group_by} {group!r} has {count} rows, above "
                    f"the expected maximum of {high} rows per group",
                    str(count),
                    group_by,
                    group,
                ))
        presence, presence_checks = _expected_group_failures(
            rule, set(groups), filtered, len(rows), ungroupable
        )
        failures += presence
        _report_group_failures(
                failures, violations, kind, severity, group_by
            )
        return len(groups) + presence_checks, skipped, filtered

    column = rule["column"]
    expected_column = rule.get("expected_column")
    tolerance = Decimal(str(rule.get("tolerance") or 0))
    for group in sorted(groups):
        group_rows = groups[group]
        total, excluded = _column_total(
            group_rows,
            headers[column],
            columns[column].get("type", "string"),
        )
        skipped += excluded
        if expected_column is None:
            expected = Decimal(str(rule["expected"]))
            expected_words = f"expected {_show_decimal(expected)}"
        else:
            totals = set()
            for row in group_rows:
                value = row.get(headers[expected_column], "")
                if value == "" or not type_is_valid(
                    value,
                    columns[expected_column].get("type", "string"),
                ):
                    continue
                number = _decimal(value)
                if number is not None:
                    totals.add(number.normalize())
            if not totals:
                failures.append((
                    f"{expected_column} is blank or invalid on "
                    f"every {group_by} {group!r} row, so that "
                    f"group's {column} subtotal could not be checked",
                    None,
                    expected_column,
                    group,
                ))
                continue
            if len(totals) > 1:
                shown = ", ".join(
                    _show_decimal(value)
                    for value in sorted(totals)[:3]
                )
                failures.append((
                    f"{expected_column} must hold one subtotal for "
                    f"{group_by} {group!r}, but it has "
                    f"{len(totals)} different values ({shown})",
                    None,
                    expected_column,
                    group,
                ))
                continue
            expected = totals.pop()
            expected_words = (
                f"expected the {expected_column} subtotal "
                f"{_show_decimal(expected)}"
            )
        with _exact_decimal(total, expected, tolerance):
            difference = total - expected
            failed = abs(difference) > tolerance
        if failed:
            message = (
                f"{column} sums to {_show_decimal(total)} within "
                f"{group_by} {group!r}, {expected_words}: "
                f"{_show_decimal(abs(difference))} "
                f"{'more' if difference > 0 else 'less'} than "
                "expected"
            )
            if tolerance:
                message += f" (tolerance {_show_decimal(tolerance)})"
            message += _excluded_note(excluded, column)
            failures.append((
                message, _show_decimal(total), column, group,
                difference, expected,
            ))
    presence, presence_checks = _expected_group_failures(
        rule, set(groups), filtered, len(rows), ungroupable
    )
    failures += presence
    _report_group_failures(
                failures, violations, kind, severity, group_by
            )
    return len(groups) + presence_checks, skipped, filtered


def _evaluate_aggregate_rule(
    rule, rows, columns, headers, violations, severity="error"
):
    """One aggregate or group rule.

    Returns (checks, skipped, filtered): checks judged, operand
    cells excluded as blank or invalid, and rows excluded by the
    rule's filter. Grouped rules judge once per group present.
    """
    arrived = [headers[name] for name in cross_rule_columns(rule)]
    kind = rule["kind"]
    if kind == "row_count_band":
        count = len(rows)
        low, high = rule.get("min_rows"), rule.get("max_rows")
        message = None
        if low is not None and count < low:
            message = (
                f"File has {count} {'row' if count == 1 else 'rows'}, "
                f"below the expected minimum of {low} rows"
            )
        elif high is not None and count > high:
            message = (
                f"File has {count} rows, above the expected "
                f"maximum of {high} rows"
            )
        if message:
            violations.append(
                _violation(
                    None, None, "row_count_band", message,
                    str(count), severity,
                )
            )
        return 1, 0, 0
    if kind == "group_unique":
        column, group_by = rule["column"], rule["group_by"]
        matched, filtered, filter_skipped = _filtered_rows(
            rule, rows, columns, headers
        )
        if rule.get("filter_column") is not None and not matched:
            failures, checks = _expected_group_failures(
                rule, set(), filtered, 0
            )
            if failures:
                _report_group_failures(
                    failures, violations, kind, severity, group_by
                )
                return checks, filter_skipped, filtered
            _zero_filter_failure(
                rule, kind, column, violations, severity
            )
            return 1, filter_skipped, filtered
        seen = {}
        present = set()
        checks = 0
        ungroupable = 0
        for row_idx, row in matched:
            value = row.get(arrived[0], "")
            group = row.get(arrived[1], "")
            if group == "" or not type_is_valid(
                group, columns[group_by].get("type", "string"),
                columns[group_by].get("date_format"),
            ):
                ungroupable += 1
                continue
            # The group arrived even when this row's value cell
            # cannot be judged; presence is about the group.
            present.add(group)
            if value == "" or not type_is_valid(
                value, columns[column].get("type", "string"),
                columns[column].get("date_format"),
            ):
                continue
            checks += 1
            key = (group, value)
            if key in seen:
                violations.append(
                    _violation(
                        row_idx + 1,
                        column,
                        "group_unique",
                        f"{column} {value!r} repeats within "
                        f"{group_by} {group!r}; first appeared in "
                        f"row {seen[key]}",
                        value,
                        severity,
                        group=group,
                        group_by=group_by,
                    )
                )
            else:
                seen[key] = row_idx + 1
        presence, presence_checks = _expected_group_failures(
            rule, present, filtered, len(matched), ungroupable
        )
        _report_group_failures(
            presence, violations, kind, severity, group_by
        )
        return checks + presence_checks, filter_skipped, filtered

    if kind in ("group_sum_equals", "group_count_band"):
        return _evaluate_group_rule(
            rule, rows, columns, headers, violations, severity
        )

    matched, filtered, filter_skipped = _filtered_rows(
        rule, rows, columns, headers
    )
    rows = [row for _, row in matched]
    if rule.get("filter_column") is not None and not rows:
        attributed = (
            rule["left"] if kind == "balance" else rule["column"]
        )
        _zero_filter_failure(rule, kind, attributed, violations, severity)
        return 1, filter_skipped, filtered
    tolerance = Decimal(str(rule.get("tolerance") or 0))
    if kind == "balance":
        left, right = rule["left"], rule["right"]
        left_total, left_excluded = _column_total(
            rows, arrived[0], columns[left].get("type", "string")
        )
        right_total, right_excluded = _column_total(
            rows, arrived[1], columns[right].get("type", "string")
        )
        with _exact_decimal(left_total, right_total, tolerance):
            difference = left_total - right_total
            failed = abs(difference) > tolerance
        if failed:
            message = (
                f"{left} sums to {_show_decimal(left_total)}, "
                f"{right} sums to {_show_decimal(right_total)}: "
                f"{left} is {_show_decimal(abs(difference))} "
                f"{'more' if difference > 0 else 'less'} than {right}"
            )
            if tolerance:
                message += f" (tolerance {_show_decimal(tolerance)})"
            message += _excluded_note(left_excluded, left)
            message += _excluded_note(right_excluded, right)
            message += _filter_note(rule, filtered, len(rows))
            violations.append(
                _violation(
                    None, left, "balance", message,
                    _show_decimal(left_total),
                    severity,
                    deviation=difference,
                    expected=right_total,
                )
            )
        return 1, left_excluded + right_excluded + filter_skipped, filtered

    column = rule["column"]
    total, excluded = _column_total(
        rows, arrived[0], columns[column].get("type", "string")
    )
    if kind == "total_band":
        low = (
            Decimal(str(rule["min"])) if rule.get("min") is not None
            else None
        )
        high = (
            Decimal(str(rule["max"])) if rule.get("max") is not None
            else None
        )
        message = None
        deviation = None
        expected = None
        if low is not None and total < low:
            expected = low
            with _exact_decimal(total, low):
                deviation = total - low
            message = (
                f"{column} sums to {_show_decimal(total)}, below "
                f"the expected minimum {_show_decimal(low)}"
            )
        elif high is not None and total > high:
            expected = high
            with _exact_decimal(total, high):
                deviation = total - high
            message = (
                f"{column} sums to {_show_decimal(total)}, above "
                f"the expected maximum {_show_decimal(high)}"
            )
        if message:
            message += _excluded_note(excluded, column)
            message += _filter_note(rule, filtered, len(rows))
            violations.append(
                _violation(
                    None, column, "total_band", message,
                    _show_decimal(total),
                    severity,
                    deviation=deviation,
                    expected=expected,
                )
            )
        return 1, excluded + filter_skipped, filtered

    # sum_equals: a constant total, or a column holding the total on
    # every row (the header-total pattern). The total column must
    # agree with itself before it can judge the sum.
    expected_column = rule.get("expected_column")
    if expected_column is None:
        expected = Decimal(str(rule["expected"]))
        expected_words = f"expected {_show_decimal(expected)}"
    else:
        totals = set()
        for row in rows:
            value = row.get(arrived[1], "")
            if value == "" or not type_is_valid(
                value, columns[expected_column].get("type", "string")
            ):
                continue
            number = _decimal(value)
            if number is not None:
                totals.add(number.normalize())
        if not totals:
            violations.append(
                _violation(
                    None,
                    expected_column,
                    "sum_equals",
                    f"{expected_column} is blank or invalid on every "
                    f"row, so the {column} total could not be "
                    f"checked{_filter_note(rule, filtered, len(rows))}",
                    None,
                    severity,
                )
            )
            return 1, excluded + filter_skipped, filtered
        if len(totals) > 1:
            shown = ", ".join(
                _show_decimal(value) for value in sorted(totals)[:3]
            )
            violations.append(
                _violation(
                    None,
                    expected_column,
                    "sum_equals",
                    f"{expected_column} must hold one total for the "
                    f"whole file, but it has {len(totals)} different "
                    f"values ({shown})",
                    None,
                    severity,
                )
            )
            return 1, excluded + filter_skipped, filtered
        expected = totals.pop()
        expected_words = (
            f"expected the {expected_column} total "
            f"{_show_decimal(expected)}"
        )
    with _exact_decimal(total, expected, tolerance):
        difference = total - expected
        failed = abs(difference) > tolerance
    if failed:
        message = (
            f"{column} sums to {_show_decimal(total)}, "
            f"{expected_words}: {_show_decimal(abs(difference))} "
            f"{'more' if difference > 0 else 'less'} than expected"
        )
        if tolerance:
            message += f" (tolerance {_show_decimal(tolerance)})"
        message += _excluded_note(excluded, column)
        message += _filter_note(rule, filtered, len(rows))
        violations.append(
            _violation(
                None, column, "sum_equals", message,
                _show_decimal(total), severity,
                deviation=difference,
                expected=expected,
            )
        )
    return 1, excluded + filter_skipped, filtered


def _evaluate_cross_rules(
    rows, contract, resolved, violations, group_aliases=None
):
    """Run cross-field rules; returns (checks run, skipped operands).

    A row is judged only when every operand arrived, is non-blank,
    and passes its own type check. Blank and type-invalid operands
    already carry their column violation (required or type), so the
    cross-field rule stays silent instead of double-flagging the same
    cell; an optional blank simply cannot be judged. Operands that
    fail range, pattern, or allowed rules are still judged: their
    values are usable, and the relationship is a separate fact.
    Required-if is the one exception to the blank rule: a blank
    target is exactly what it flags, judged whenever the trigger
    cell is non-blank, by exact string match. A rule whose column
    is missing from the file is skipped whole: the missing-column
    violation already says what to fix. Cross-field violations are
    errors unless the rule carries warning severity; either way
    they count in the attributed column's stats, and errors count
    in the score and the bad-row split.

    Aggregate rules (sum, balance, bands) judge the whole file once,
    so each counts as one check and its violation is file-level
    (row None): no single row is blamed, the clean/bad split is
    untouched, and the verdict fails only when the rule severity is error. Sums follow
    spreadsheet SUM semantics: blank and type-invalid cells are
    excluded and counted in the returned skipped total, and the
    violation message discloses the exclusion. A sum rule whose
    total column holds no usable value fails visibly instead of
    skipping: a control that never ran must not look like a pass.
    Group-unique judges row by row like the
    column unique rule, scoped to each group value. Grouped
    aggregates (group sum, group count band) judge once per group
    present, so their check count is the number of groups.
    Filtered rules (whole-file and grouped) count only rows whose
    filter cell matches a listed value; rows that do not match
    are returned in the filtered total, disclosed separately from
    skipped cells, and zero matching rows fail visibly. An
    expected-group list adds one presence check per listed group
    whether it arrived or not, so a missing group is a violation
    and the denominator never shrinks when a group vanishes;
    strict mode adds one check per arrived unlisted group.
    """
    rules = contract.get("cross_rules") or []
    if not rules:
        return 0, 0, 0
    columns = {
        column["name"]: column
        for column in contract.get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    checks = 0
    skipped = 0
    filtered = 0
    base_violations = violations
    for index, rule in enumerate(rules):
        # Named expected lists resolve to values for judging; the
        # saved contract keeps the reference.
        rule = materialize_expected_list(contract, rule)
        # Rename-transition aliases: either name satisfies the
        # presence check for rules reading that list (or the one
        # embedded rule). Attached to the judging copy only; the
        # saved contract and its fingerprint never carry them.
        aliases = [
            (alias["old"], alias["new"])
            for alias in group_aliases or []
            if alias.get("group_by") == rule.get("group_by")
            and (
                alias.get("list_name") == rule.get("expected_list")
                if alias.get("list_name")
                else alias.get("rule_index") == index
                and not rule.get("expected_list")
            )
        ]
        if aliases:
            rule = dict(rule, _group_aliases=aliases)
        violations = _RuleViolations(
            base_violations, cross_rule_fingerprint(rule)
        )
        names = cross_rule_columns(rule)
        arrived = [resolved.get(name) for name in names]
        if any(header is None for header in arrived):
            # Expected groups flag by name even when the rule
            # cannot judge rows: an empty delivery, or the group
            # column missing from the header. Absence costs the
            # same presence checks however it arrives, so a
            # sender cannot dilute it by choosing the cheapest
            # representation. The missing-column violation, when
            # there is one, stays a separate fact.
            if (
                rule.get("kind") in GROUP_KINDS
                and rule.get("expected_groups")
                and resolved.get(rule.get("group_by")) is None
            ):
                severity = rule.get("severity")
                if severity not in SEVERITIES:
                    severity = "error"
                failures, presence = _expected_group_failures(
                    rule, set(), 0, 0
                )
                _report_group_failures(
                    failures, violations, rule["kind"], severity,
                    rule.get("group_by"),
                )
                checks += presence
            continue
        kind = rule["kind"]
        severity = rule.get("severity")
        if severity not in SEVERITIES:
            severity = "error"
        if kind in (
            "sum_equals", "balance", "total_band",
            "row_count_band", "group_unique",
            "group_sum_equals", "group_count_band",
        ):
            headers = dict(zip(names, arrived))
            judged, rule_skipped, rule_filtered = (
                _evaluate_aggregate_rule(
                    rule, rows, columns, headers, violations, severity
                )
            )
            checks += judged
            skipped += rule_skipped
            filtered += rule_filtered
            continue
        for row_idx, row in enumerate(rows):
            row_num = row_idx + 1
            values = [row.get(header, "") for header in arrived]
            if kind == "required_if":
                when_value, target = values
                if when_value == "":
                    continue
                checks += 1
                if when_value == rule["when_value"] and target == "":
                    violations.append(
                        _violation(
                            row_num,
                            names[1],
                            "required_if",
                            f"{names[1]} is required when "
                            f"{names[0]} is {rule['when_value']!r}",
                            target,
                            severity,
                        )
                    )
                continue
            if any(value == "" for value in values):
                continue
            if any(
                not type_is_valid(
                    value,
                    columns[name].get("type", "string"),
                    columns[name].get("date_format"),
                )
                for name, value in zip(names, values)
            ):
                continue
            checks += 1
            if kind == "date_order":
                left, right = (
                    parse_date(
                        value, columns[name].get("date_format")
                    )[0]
                    for name, value in zip(names, values)
                )
                if left > right:
                    violations.append(
                        _violation(
                            row_num,
                            names[1],
                            "date_order",
                            f"{names[1]} {values[1]} is before "
                            f"{names[0]} {values[0]}",
                            values[1],
                            severity,
                        )
                    )
            elif kind == "compare":
                left, right = (_decimal(value) for value in values)
                if left is None or right is None:
                    checks -= 1
                    continue
                tolerance = Decimal(str(rule.get("tolerance") or 0))
                op = rule["op"]
                with _exact_decimal(left, right, tolerance):
                    failed = (
                        (op == "lte" and left > right + tolerance)
                        or (op == "gte" and left < right - tolerance)
                        or (op == "eq" and abs(left - right) > tolerance)
                    )
                if failed:
                    words = {
                        "lte": "more than",
                        "gte": "less than",
                        "eq": "not equal to",
                    }[op]
                    message = (
                        f"{names[0]} {values[0]} is {words} "
                        f"{names[1]} {values[1]}"
                    )
                    if tolerance:
                        message += (
                            f" (tolerance {_show_decimal(tolerance)})"
                        )
                    violations.append(
                        _violation(
                            row_num, names[0], "compare", message,
                            values[0], severity,
                        )
                    )
            elif kind == "product":
                left, right, result = (
                    _decimal(value) for value in values
                )
                if left is None or right is None or result is None:
                    checks -= 1
                    continue
                tolerance = Decimal(str(rule.get("tolerance") or 0))
                relative = Decimal(
                    str(rule.get("relative_tolerance") or 0)
                )
                with _exact_decimal(
                    left, right, result, tolerance, relative
                ):
                    expected = left * right
                    allowed = tolerance + relative * abs(expected)
                    failed = abs(result - expected) > allowed
                if failed:
                    message = (
                        f"{names[0]} {values[0]} x {names[1]} "
                        f"{values[1]} is {_show_decimal(expected)}, "
                        f"not {names[2]} {values[2]}"
                    )
                    if allowed:
                        message += (
                            f" (tolerance {_show_decimal(allowed)})"
                        )
                    violations.append(
                        _violation(
                            row_num,
                            names[2],
                            "product",
                            message,
                            values[2],
                            severity,
                        )
                    )
    return checks, skipped, filtered



GUARD_REASON_ORDER = (
    "ceiling",
    "deviation",
    "aggregate_cap",
    "aggregate_deviation_cap",
)
GUARD_REASON_LABELS = {
    "ceiling": "the ceiling",
    "deviation": "the deviation bound",
    "aggregate_cap": "the dataset aggregate cap",
    "aggregate_deviation_cap": (
        "the dataset aggregate deviation cap"
    ),
}


def guard_reason_totals(detail):
    """Aggregate (precedence, guard) reason counts across the
    per-acknowledgement excess detail. Precedence counts each
    excess warning once, under the first guard that fired;
    guard counts every guard that demonstrably fired, so one
    warning can appear under more than one guard and the guard
    counts do not add up to the excess total. Counts only:
    no acknowledged values or group names, so the totals are
    safe for alerts, share pages, and the digest."""
    precedence = {}
    guards = {}
    for item in detail or []:
        for reason, count in (item.get("reasons") or {}).items():
            if count:
                precedence[reason] = (
                    precedence.get(reason, 0) + count
                )
        for reason, count in (
            item.get("guard_reasons") or {}
        ).items():
            if count:
                guards[reason] = guards.get(reason, 0) + count
    ordered = [
        reason for reason in GUARD_REASON_ORDER
        if reason in precedence or reason in guards
    ] + sorted(
        (set(precedence) | set(guards))
        - set(GUARD_REASON_ORDER)
    )
    return (
        {reason: precedence[reason] for reason in ordered
         if reason in precedence},
        {reason: guards[reason] for reason in ordered
         if reason in guards},
    )


def guard_disclosure(detail):
    """One plain sentence naming every guard that fired on
    excess warnings, or None when the guard counts match the
    precedence counts already disclosed (nothing was hidden
    behind another guard). Non-additive wording is explicit
    because one warning can sit under several guards."""
    precedence, guards = guard_reason_totals(detail)
    if not guards or guards == precedence:
        return None
    parts = ", ".join(
        f"{count} past {GUARD_REASON_LABELS.get(reason, reason)}"
        for reason, count in guards.items()
    )
    total = sum(precedence.values())
    return (
        f"The {total} excess warning"
        f"{'s are' if total != 1 else ' is'} counted once "
        "each in the totals above. Counting every "
        "acknowledgement guard that fired, including ones "
        "hidden behind another (one warning can appear "
        "under more than one guard, so these counts do "
        f"not add up): {parts}."
    )


def _excess_detail(matcher):
    """Per-acknowledgement excess breakdown from a matcher, or []
    when the matcher carries no tallies."""
    excess_by_ack = getattr(matcher, "excess_by_ack", None)
    ack_info = getattr(matcher, "ack_info", None)
    if not excess_by_ack or not ack_info:
        return []
    detail = []
    for ack_id, excess in excess_by_ack.items():
        info = ack_info.get(ack_id, {})
        detail.append(
            {
                "acknowledgement_id": ack_id,
                "column": info.get("column"),
                "rule": info.get("rule"),
                "value": info.get("value"),
                "group": info.get("group"),
                "group_by": info.get("group_by"),
                "ceiling": info.get("ceiling"),
                "matched": info.get("matched"),
                "excess": excess,
                "reasons": info.get("excess_reasons", {}),
                "guard_reasons": info.get("guard_reasons", {}),
                "deviation_bound": info.get("deviation_bound"),
                "provisional": bool(info.get("provisional")),
            }
        )
    detail.sort(key=lambda item: -item["excess"])
    return detail


def validate(
    rows: list[dict[str, str]], contract: dict, *, counts=None,
    acknowledged=None, group_aliases=None,
) -> dict:
    """Validate rows against a contract.

    acknowledged, when given, is a matcher (column, rule, value)
    marking warning violations the owner has accepted for now:
    they stay listed, marked acknowledged, but weigh zero in the
    score and stay out of the warnings count (see ViolationCounts).
    It applies only when counts is not supplied by the caller. A
    matcher may carry an excess tally (matches past an
    acknowledgement growth ceiling); it is reported as
    acknowledgement_excess_warnings so the growth is disclosed
    next to the counts it rejoined. group_aliases carries active
    rename transitions ({list_name, rule_index, group_by, old,
    new}): either name satisfies expected-group presence while
    the transition runs.
    """
    validate_contract(contract)
    header = [key for key in rows[0] if key is not None] if rows else []
    resolved, conflicts = resolve_columns(header, contract)
    validate_rows(
        rows, contract, present=sum(1 for arrived in resolved.values() if arrived)
    )
    violations = (
        counts if counts is not None else ViolationCounts(acknowledged)
    )
    checks_run = 0
    column_stats = {}

    columns = contract.get("columns", [])

    # A canonical name and its alias (or two aliases) in one file is
    # ambiguous: which column feeds the contract? Report it as an
    # error and check values under the canonical name (resolve_columns
    # already picked it), so the rest of the run stays meaningful.
    for name, arrived_names in conflicts:
        checks_run += 1
        violations.append(
            _violation(
                None,
                name,
                "alias_conflict",
                f"{name} arrived under more than one header "
                f"({', '.join(arrived_names)}); send only one of them",
                None,
            )
        )

    for col in columns:
        name = col.get("name")
        if not name:
            continue
        col_type = col.get("type", "string")
        # Effective severity per rule kind: a per-rule override in
        # severity_rules wins over the column severity.
        severity = {
            rule: column_rule_severity(col, rule)
            for rule in SEVERITY_RULES
        }
        required = col.get("required", False)
        unique = col.get("unique", False)
        minv = col.get("min")
        maxv = col.get("max")
        pattern = col.get("pattern")
        date_format = col.get("date_format")
        allowed_values = col.get("allowed") or []
        allowed = set(allowed_values)
        examples = ", ".join(repr(shorten(v, 40)) for v in allowed_values[:3])
        allowed_message = f"{name} must match one of {len(allowed_values)} allowed values ({examples})"

        # Missing column check. The column may arrive under an alias.
        arrived = resolved.get(name)
        if not rows or arrived is None:
            checks_run += 1
            violations.append(
                _violation(
                    None,
                    name,
                    "missing_column",
                    f"{name} is missing from the data",
                    None,
                    severity["missing"],
                )
            )
            column_stats[name] = {
                "nulls": 0,
                "distinct": 0,
                "violations": 1,
                "warnings": (
                    1
                    if severity["missing"] == "warning"
                    and not violations.column_acknowledged[name]
                    else 0
                ),
            }
            if violations.column_acknowledged[name]:
                column_stats[name]["acknowledged_warnings"] = (
                    violations.column_acknowledged[name]
                )
            continue

        seen = {}
        nulls = 0
        distinct_values = set()

        # Compile the user pattern once per column. An invalid pattern is
        # skipped (dataset creation rejects bad patterns; this is defense
        # in depth). An unsafe one raises PatternUnsafeError, which
        # execute_run turns into a blocked dataset instead of running it
        # -- this is what protects datasets stored before the
        # creation-time check existed.
        compiled_pattern = None
        if pattern:
            try:
                compiled_pattern = redos.compile_pattern(pattern)
            except re.error:
                compiled_pattern = None
            except redos.PatternUnsafeError as exc:
                exc.column = name
                exc.pattern = pattern
                raise

        for row_idx, row in enumerate(rows):
            value = row.get(arrived, "")
            row_num = row_idx + 1

            # Presence / required check.
            checks_run += 1
            if value == "":
                nulls += 1
                if required:
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "required",
                            f"{name} is required but empty",
                            value,
                            severity["required"],
                        )
                    )
                continue

            # Type check.
            checks_run += 1
            if not type_is_valid(value, col_type, date_format):
                if col_type == "date" and parse_date(value, date_format)[1]:
                    message = (
                        f"{name} date {value!r} is ambiguous "
                        "(month/day or day/month); use YYYY-MM-DD or "
                        "declare the column date format"
                    )
                else:
                    message = f"{name} must be a valid {col_type}"
                violations.append(
                    _violation(
                        row_num, name, "type", message, value,
                        severity["type"],
                    )
                )
                continue

            # Range check.
            if col_type in ("integer", "number", "date") and (
                minv is not None or maxv is not None
            ):
                comparable = _comparable(value, col_type, date_format)
                if minv is not None:
                    checks_run += 1
                    if comparable < _coerce_limit(minv, col_type, date_format):
                        violations.append(
                            _violation(
                                row_num,
                                name,
                                "range",
                                f"{name} must be at least {minv}",
                                value,
                                severity["range"],
                            )
                        )
                if maxv is not None:
                    checks_run += 1
                    if comparable > _coerce_limit(maxv, col_type, date_format):
                        violations.append(
                            _violation(
                                row_num,
                                name,
                                "range",
                                f"{name} must be at most {maxv}",
                                value,
                                severity["range"],
                            )
                        )

            # Pattern check (full match, wall-clock guarded). A timeout
            # raises PatternTimeoutError out of validate(); execute_run
            # turns it into a blocked dataset instead of hanging the
            # worker thread.
            if compiled_pattern is not None:
                checks_run += 1
                try:
                    matched = redos.safe_fullmatch(compiled_pattern, value)
                except redos.PatternTimeoutError as exc:
                    exc.column = name
                    exc.pattern = pattern
                    raise
                if not matched:
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "pattern",
                            f"{name} must match pattern {shorten(pattern, 150)!r}",
                            value,
                            severity["pattern"],
                        )
                    )

            # Allowed values check.
            if allowed:
                checks_run += 1
                if value not in allowed:
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "allowed",
                            allowed_message,
                            value,
                            severity["allowed"],
                        )
                    )

            # Uniqueness check.
            if unique:
                checks_run += 1
                if value in seen:
                    first_row = seen[value] + 1
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "unique",
                            (
                                f"{name} must be unique; value "
                                f"first appeared in row {first_row}"
                            ),
                            value,
                            severity["unique"],
                        )
                    )
                else:
                    seen[value] = row_idx

            if not unique:
                distinct_values.add(value)

        column_stats[name] = {
            "nulls": nulls,
            "distinct": len(seen if unique else distinct_values),
            "violations": violations.columns[name],
            "warnings": violations.column_warnings[name],
        }
        if violations.column_acknowledged[name]:
            column_stats[name]["acknowledged_warnings"] = (
                violations.column_acknowledged[name]
            )

    errors_before_cross = violations.errors
    warnings_before_cross = violations.warnings
    acknowledged_before_cross = violations.acknowledged_warnings
    cross_checks, cross_skipped, cross_filtered = _evaluate_cross_rules(
        rows, contract, resolved, violations,
        group_aliases=group_aliases,
    )
    checks_run += cross_checks
    finalize = getattr(
        violations._acknowledged_matcher, "finalize", None
    )
    if finalize is not None:
        demoted, promoted = finalize()
        if demoted or promoted:
            violations.reallocate_acknowledged(demoted, promoted)
    for name, stats in column_stats.items():
        stats["violations"] = violations.columns[name]
        stats["warnings"] = violations.column_warnings[name]
        if violations.column_acknowledged[name]:
            stats["acknowledged_warnings"] = (
                violations.column_acknowledged[name]
            )
        else:
            stats.pop("acknowledged_warnings", None)

    errors = violations.errors
    warnings = violations.warnings
    acknowledged_warnings = violations.acknowledged_warnings
    total_rows = len(rows)

    # Score: 100 * (1 - (errors + 0.25 * warnings) / checks_run),
    # floored at 0. A warning weighs a quarter of an error, so a
    # warn-only delivery still scores below 100 but never fails:
    # passed means zero errors, with or without warnings.
    # Acknowledged warnings weigh zero, are not in warnings, and
    # their checks leave the denominator too, so acknowledged
    # volume can never dilute the penalty from actionable
    # violations.
    if total_rows == 0 and columns:
        score = 0.0
    else:
        weighted = errors + WARNING_SCORE_WEIGHT * warnings
        denominator = max(1, checks_run - acknowledged_warnings)
        score = round(100 * (1 - weighted / denominator), 1)
        if score < 0:
            score = 0.0

    return {
        "score": score,
        "passed": errors == 0,
        "passed_with_warnings": errors == 0 and warnings > 0,
        "total_rows": total_rows,
        "checks_run": checks_run,
        # Cross-field share of the denominator, so a score change
        # after adding rules can be read honestly.
        "cross_checks_run": cross_checks,
        "cross_errors": errors - errors_before_cross,
        # Operand cells excluded from aggregate sums (blank or
        # type-invalid), counted per rule. Disclosed, never silent.
        "cross_skipped": cross_skipped,
        # Rows excluded by aggregate rule filters, counted per
        # rule. Chosen exclusions, disclosed separately from the
        # blank or invalid cells in cross_skipped.
        "cross_filtered": cross_filtered,
        "cross_warnings": warnings - warnings_before_cross,
        "cross_acknowledged_warnings": (
            acknowledged_warnings - acknowledged_before_cross
        ),
        "acknowledged_warnings": acknowledged_warnings,
        # Warnings that matched an acknowledgement group but grew
        # past its ceiling: counted in warnings above, disclosed
        # here so the excess is never silent.
        "acknowledgement_excess_warnings": getattr(
            acknowledged, "excess", 0
        ) if counts is None else 0,
        # Which acknowledgement each excess warning belonged to, so
        # the run page can name the group, its ceiling, and the
        # reconciliation instead of a bare total.
        "acknowledgement_excess_detail": _excess_detail(acknowledged)
        if counts is None else [],
        # Guard totals across the detail: precedence counts
        # each excess warning once; guard counts every guard
        # that fired and do not add up (see guard_reason_totals).
        "acknowledgement_excess_reasons": guard_reason_totals(
            _excess_detail(acknowledged)
        )[0] if counts is None else {},
        "acknowledgement_guard_reasons": guard_reason_totals(
            _excess_detail(acknowledged)
        )[1] if counts is None else {},
        # Acknowledgements given freed aggregate-cap credit
        # under the least-recently-credited rotation, so the
        # run page can say rotation happened.
        "acknowledgement_refill_credited": len(
            getattr(acknowledged, "refill_credited", [])
        ) if counts is None else 0,
        # Subsets of the excess above, by guard: warnings held
        # back by the dataset aggregate cap, and numeric
        # aggregate warnings whose deviation outgrew the bound
        # the owner acknowledged. The cap that applied is
        # reported so the run page can name it.
        "acknowledgement_aggregate_excess_warnings": getattr(
            acknowledged, "aggregate_excess", 0
        ) if counts is None else 0,
        "acknowledgement_deviation_excess_warnings": getattr(
            acknowledged, "deviation_excess", 0
        ) if counts is None else 0,
        "acknowledgement_aggregate_cap": getattr(
            acknowledged, "aggregate_cap", None
        ) if counts is None else None,
        # Subset held back by the dataset cap on total
        # acknowledged absolute deviation, the cap that
        # applied, and the subset whose limits are still
        # provisional recorded guards.
        "acknowledgement_aggregate_deviation_excess_warnings": (
            getattr(
                acknowledged,
                "aggregate_deviation_excess",
                0,
            )
            if counts is None else 0
        ),
        "acknowledgement_aggregate_deviation_cap": getattr(
            acknowledged, "aggregate_deviation_cap", None
        ) if counts is None else None,
        "acknowledgement_provisional_excess_warnings": getattr(
            acknowledged, "provisional_excess", 0
        ) if counts is None else 0,
        # Columns that arrived under an alias: {contract name: header
        # name in the file}. Canonical arrivals are not listed.
        "column_sources": {
            name: arrived
            for name, arrived in resolved.items()
            if arrived and arrived != name
        },
        **violations.result(),
        "column_stats": column_stats,
        "summary": {"errors": errors, "warnings": warnings},
    }
