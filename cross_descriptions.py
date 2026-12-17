"""Plain word cross-rule descriptions (track HG).

Extracted verbatim from cross_validation.py: describe_cross_rule
and its word helpers, plus run summary groups. cross_validation
re-exports every name here so existing callers are unchanged.
This leaf never imports cross_validation, cross_rules or engine;
patch names here, not on cross_validation, to affect internal
calls.
"""

from primitives import _show_rule_number
from cross_core import expected_group_values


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


