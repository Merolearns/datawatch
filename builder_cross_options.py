"""Cross-rule builder form field readers and rule options (track OD).

Extracted from builder_cross_parse.py: the shared form field
readers (single field, one-value-per-line list, numeric
tolerance) and the per-rule option attachment (optional row
filter, expected groups, severity). Leaf module: imports only
math and engine, never builder_cross_parse,
builder_cross_forms, builder_forms, builder_routes, or app.
builder_cross_parse re-exports every name here identically, so
existing callers are unchanged. Patch target for these helpers
is builder_cross_options: calls inside this module resolve
through this module's globals, while the parser binds the
readers through builder_cross_parse (the identical objects
until patched). Capture audit: the original nested readers
captured nothing from the enclosing scope; every value arrived
as a parameter, the tolerance reader read the sibling field
reader and the math module global, and both resolve to the
identical objects here. The moved functions pickle under the
builder_cross_options path; old pickles resolve through the
builder_cross_parse re-export, and no persisted function
payloads are known in the app.
"""

import math

import engine


def _form_field(values, i):
    return values[i].strip() if i < len(values) else ""


def _form_lines(values, i):
    # One value per line, so values containing commas work.
    if i >= len(values):
        return []
    return [
        value.strip()
        for value in values[i].splitlines()
        if value.strip()
    ]


def _form_tolerance(values, i, label):
    raw = _form_field(values, i)
    if not raw:
        return None, None
    try:
        number = float(raw)
    except ValueError:
        return None, f"Cross-field rule {label} must be a number."
    if not math.isfinite(number):
        return None, f"Cross-field rule {label} must be a finite number."
    return number, None


def _attach_rule_options(rule, i, filter_columns, filter_values,
                         expected_groups, expected_lists,
                         strict_groups, rule_severities):
    """Attach the optional per-rule options to a parsed rule.

    Mutates rule in place; returns an error string or None.
    """
    # Optional row filter on aggregate and grouped rules:
    # count only rows whose filter column matches one of the
    # typed values, one per line so commas in values work.
    filter_column = _form_field(filter_columns, i)
    values = _form_lines(filter_values, i)
    if filter_column or values:
        if rule["kind"] not in engine.FILTERABLE_KINDS:
            return (
                "Only sum, balance, total band, and grouped "
                "rules can count filtered rows; clear the "
                "filter fields on this rule."
            )
        if not filter_column or not values:
            return (
                "A filtered rule needs both a filter column "
                "and the values that count, or neither."
            )
        rule["filter_column"] = filter_column
        rule["filter_values"] = values
    # Optional expected groups on grouped rules: groups that
    # must arrive every delivery, one per line; strict mode
    # also flags arrived groups outside the list.
    groups = _form_lines(expected_groups, i)
    list_name = _form_field(expected_lists, i)
    strict = _form_field(strict_groups, i)
    if groups or list_name or strict:
        if rule["kind"] not in engine.GROUP_KINDS:
            return (
                "Only grouped rules can expect named groups; "
                "clear the expected groups on this rule."
            )
        if strict not in ("", "yes"):
            return "Strict groups is on or off."
        if groups and list_name:
            return (
                "A grouped rule takes its expected groups from "
                "one place: the typed list or a named list, "
                "not both. Clear one of them."
            )
        if strict == "yes" and not groups and not list_name:
            return (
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
    severity = _form_field(rule_severities, i)
    if severity == "warning":
        rule["severity"] = "warning"
    elif severity not in ("", "error"):
        return (
            "Cross-field rule severity must be error or warning."
        )
    return None
