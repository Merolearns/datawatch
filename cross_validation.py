"""Cross-rule validation and descriptions (track FX).

Extracted verbatim from cross_rules.py: rule validation,
expected groups and rename pairing entry points, and plain
word rule descriptions. cross_rules re-exports every name
here so existing callers are unchanged. This leaf never
imports cross_rules or engine; patch names here, not on
cross_rules, to affect internal calls.
"""

import json
import math

import parser_caps
from primitives import _show_rule_number, type_is_valid
from cross_core import (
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
    cross_rule_columns,
    expected_group_values,
)
from cross_aggregate import _filtered_rows, pair_group_renames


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
                    or not 0 <= value <= parser_caps.MAX_ROWS
                ):
                    raise ValueError(
                        f"Row count rule {key} must be a whole "
                        f"number from 0 to {parser_caps.MAX_ROWS:,}."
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
                    or not 0 <= value <= parser_caps.MAX_ROWS
                ):
                    raise ValueError(
                        f"Group count rule {key} must be a whole "
                        f"number from 0 to {parser_caps.MAX_ROWS:,}."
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


