"""Cross-field and aggregate contract rules (track ES).

Extracted verbatim from engine.py: rule validation, expected
groups and rename pairing, rule descriptions, and evaluation.
engine re-exports every name here so existing callers are
unchanged. Constants live in cross_core.py (track FU) and are
re-exported here.
Generic primitives live in primitives.py (track EU) and are
re-exported here too. Aggregate evaluation lives in
cross_aggregate.py (track FV) and is re-exported here.
"""

import json
import math
from decimal import Decimal

import parsers
import primitives  # noqa: F401
from primitives import (  # noqa: F401
    _ISO_DATE,
    _SLASH_DATE,
    _comparable,
    _decimal,
    _decimal_sum,
    _exact_decimal,
    _semantic_number,
    _show_decimal,
    _show_rule_number,
    _violation,
    parse_date,
    type_is_valid,
)
from cross_core import (  # noqa: F401
    COMPARE_OPS,
    CROSS_RULE_KINDS,
    FILTERABLE_KINDS,
    GROUP_KINDS,
    MAX_AGGREGATE_VALUE,
    MAX_ALLOWED_VALUE,
    MAX_CROSS_RULES,
    MAX_EXPECTED_GROUPS,
    MAX_EXPECTED_LISTS,
    MAX_EXPECTED_LIST_NAME,
    MAX_FILTER_VALUES,
    MAX_TOLERANCE,
    SEVERITIES,
    _RuleViolations,
    _semantic_cross_rule,
    cross_rule_columns,
    cross_rule_fingerprint,
    expected_group_values,
    materialize_expected_list,
)
from cross_aggregate import (  # noqa: F401
    _column_total,
    _edit_distance,
    _evaluate_aggregate_rule,
    _evaluate_group_rule,
    _excluded_note,
    _expected_group_failures,
    _filter_note,
    _filtered_rows,
    _group_rows,
    _normalize_group_name,
    _report_group_failures,
    _zero_filter_failure,
    group_names_look_alike,
    pair_group_renames,
)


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
                    or not 0 <= value <= parsers.MAX_ROWS
                ):
                    raise ValueError(
                        f"Row count rule {key} must be a whole "
                        f"number from 0 to {parsers.MAX_ROWS:,}."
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
                    or not 0 <= value <= parsers.MAX_ROWS
                ):
                    raise ValueError(
                        f"Group count rule {key} must be a whole "
                        f"number from 0 to {parsers.MAX_ROWS:,}."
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


def _band_words(low, high):
    if low is not None and high is not None:
        return (
            f"between {_show_rule_number(low)} and "
            f"{_show_rule_number(high)}"
        )
    if low is not None:
        return f"at least {_show_rule_number(low)}"
    return f"at most {_show_rule_number(high)}"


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


