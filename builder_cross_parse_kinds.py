"""Per-kind cross-rule construction for the builder form (track RF).

Extracted verbatim from builder_cross_parse.py: the branch chain
that turns one started builder form row into a cross-field rule
dict, one branch per rule kind. Leaf module: imports nothing, and
never builder_cross_parse, builder_cross_forms, builder_forms,
builder_routes, or app. builder_cross_parse imports the builder
and calls it from its row loop at the exact original position, so
existing callers are unchanged. Patch target for the per-kind
bodies is builder_cross_parse_kinds; the parser resolves the
builder through its own module globals, so patching
builder_cross_parse's binding intercepts the parse path. The
field and tolerance readers are passed in by the parser (they
live in builder_cross_options), so their behavior and error
wording are unchanged. Returns (rule, None) on success and
(None, error) on the first problem, exactly as the inline chain
did. Pinned by tests/test_builder_cross_parse_kinds_rf.py.
"""


def _build_cross_rule(kind, i, field, tolerance, *, lefts, ops,
                      rights, results, tolerances, relatives,
                      when_values, expecteds, minimums, maximums):
    """Build one cross-field rule dict from form row i.

    kind is already validated by the caller. field and tolerance
    are the shared form readers from builder_cross_options.
    """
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
    return rule, None
