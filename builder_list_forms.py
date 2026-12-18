"""Builder expected-list form helpers (track KN).

Extracted verbatim from builder_forms.py: named expected-list
form parsing and the expected-list builder row builders. Leaf
module: imports only engine, never builder_forms, builder_routes
or app. builder_forms re-exports every name below identically,
so existing callers are unchanged. Patch targets: the resident
_parse_contract_form looks _parse_expected_lists_form up on
builder_forms, and builder_infer_routes/builder_new_routes hold
bound imports, so patch the namespace where the caller looks
the name up; patch builder_list_forms only for leaf-internal
calls. Pinned by
tests/test_builder_list_forms_kn.py.
"""

import engine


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
