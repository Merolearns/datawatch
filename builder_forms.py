"""Dataset builder form helpers (track FA).

Extracted verbatim from builder_routes.py: contract form
parsing, expected-list and cross-rule form parsing, and the
builder prefill row builders. Leaf module: imports only math
and engine, never builder_routes or app. builder_routes
re-exports every name below identically, so existing callers
(including the app.py re-exports for the trust route) are
unchanged. Pinned by tests/test_builder_split_fa.py.
"""

import math

import engine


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
