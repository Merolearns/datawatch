"""Group rename review: apply the rename to the contract (track QS).

Extracted verbatim from group_rename_review; group_rename_review
re-exports apply_group_rename so existing callers are unchanged.
Patch target for apply_group_rename is group_rename_apply.
Imports the standard library only; never imports
group_rename_review, group_rename, or store.
"""


def apply_group_rename(
    contract, list_name, rule_index, expected, arrived, transition
):
    """Apply an accepted rename to the contract dict in place.

    Replaces the expected value with the arrived one in the named
    expected list (or the rule's embedded expected groups). With
    transition, both names stay in the list for the transition
    span instead. Returns (list_count, None) on success or
    (None, error) when the list or rule no longer matches what
    the suggestion was made against, or the arrived value is
    already present. The contract is left untouched on error.
    """
    if list_name:
        values = (contract.get("expected_lists") or {}).get(
            list_name
        )
        if not isinstance(values, list) or expected not in values:
            return None, "That expected list has changed."
        if arrived in values:
            return None, "That group is already in the list."
        contract["expected_lists"][list_name] = (
            [*values, arrived]
            if transition
            else [
                arrived if value == expected else value
                for value in values
            ]
        )
        return len(contract["expected_lists"][list_name]), None
    rules = contract.get("cross_rules") or []
    if not 0 <= rule_index < len(rules):
        return None, "That rule has changed."
    values = rules[rule_index].get("expected_groups") or []
    if expected not in values:
        return None, "That expected list has changed."
    if arrived in values:
        return None, "That group is already in the list."
    rules[rule_index]["expected_groups"] = (
        [*values, arrived]
        if transition
        else [
            arrived if value == expected else value
            for value in values
        ]
    )
    return len(rules[rule_index]["expected_groups"]), None
