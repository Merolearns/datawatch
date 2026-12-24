"""Expected group and named list validation (track QY).

Extracted verbatim from expected_groups.py: the shared group
value shape check plus validation of named expected lists and
of expected groups on grouped rules. expected_groups
re-exports every name here so existing callers are unchanged.
This leaf never imports expected_groups, cross_validation,
cross_rules or engine; patch names here, not on
expected_groups, to affect internal calls.
"""

from cross_core import (
    GROUP_KINDS,
    MAX_ALLOWED_VALUE,
    MAX_EXPECTED_GROUPS,
    MAX_EXPECTED_LISTS,
    MAX_EXPECTED_LIST_NAME,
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
