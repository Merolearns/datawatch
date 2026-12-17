"""Contract inference and stricter-check suggestions for the free checker.

Moved verbatim from checker.py (track HL). Patch checker_inference,
not checker, for these names: checker re-exports them identically,
but leaf-internal calls resolve here.
"""

import re

import engine
from checker_templates import _col, _num


def _identity_column(name):
    # Token match, not substring: order_id and customer email count,
    # valid, paid, and grid do not.
    tokens = re.split(r"[^a-z0-9]+", name.casefold())
    return any(t in ("id", "email", "sku", "code") for t in tokens)


def infer_contract(name, header, rows):
    columns = []
    for idx, col in enumerate(header):
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        col_type = next(
            (
                t
                for t in ("integer", "number", "date", "email", "boolean")
                if filled and all(engine.type_is_valid(v, t) for v in filled)
            ),
            "string",
        )
        identity = _identity_column(col)
        columns.append(
            _col(
                col,
                col_type,
                required=bool(values) and len(filled) == len(values),
                unique=identity and bool(filled) and len(set(filled)) == len(filled),
            )
        )
    return {"name": name, "columns": columns}


def suggest_checks(header, rows, contract):
    """Stricter checks worth offering on an inferred contract.

    Inference only asserts what this one file already satisfies, so a
    dirty first file can pass clean: blanks make a column not required,
    a negative amount sets no minimum. These heuristics name the checks
    a person would probably want, with the counts behind each one. They
    are suggestions only, never applied unless the visitor picks them.
    Order is deterministic (contract column order, then required,
    minimum, unique) so a re-run form can reference them by index.
    """
    by_name = {c["name"]: c for c in contract["columns"]}
    suggestions = []
    for idx, name in enumerate(header):
        col = by_name.get(name)
        if col is None:
            continue
        values = [r[idx] for r in rows]
        filled = [v for v in values if v]
        blanks = len(values) - len(filled)
        if not col["required"] and blanks and len(filled) > blanks:
            suggestions.append(
                {
                    "column": name,
                    "rule": "required",
                    "label": f"Require {name} on every row",
                    "reason": (
                        f"{len(filled)} of {len(values)} rows have a value; "
                        f"{blanks} {'is' if blanks == 1 else 'are'} blank."
                    ),
                }
            )
        if col["type"] in ("integer", "number") and col["min"] is None:
            negatives = sum(1 for v in filled if _num(v) is not None and _num(v) < 0)
            if negatives:
                suggestions.append(
                    {
                        "column": name,
                        "rule": "min",
                        "label": f"Require {name} to be at least 0",
                        "reason": (
                            f"{negatives} of {len(filled)} values "
                            f"{'is' if negatives == 1 else 'are'} negative."
                        ),
                    }
                )
        identity = _identity_column(name)
        if identity and not col["unique"] and filled:
            dupes = len(filled) - len(set(filled))
            if dupes:
                suggestions.append(
                    {
                        "column": name,
                        "rule": "unique",
                        "label": f"Require {name} to be unique",
                        "reason": (
                            f"{dupes} value{'s repeat' if dupes != 1 else ' repeats'} "
                            f"across {len(filled)} filled rows."
                        ),
                    }
                )
    return suggestions


def apply_suggestions(contract, suggestions, indexes):
    """Copy of contract with the picked suggestions applied, plus labels."""
    picked = [
        suggestions[i] for i in dict.fromkeys(indexes) if 0 <= i < len(suggestions)
    ]
    columns = [dict(c) for c in contract["columns"]]
    by_name = {c["name"]: c for c in columns}
    for s in picked:
        col = by_name.get(s["column"])
        if col is None:
            continue
        if s["rule"] == "required":
            col["required"] = True
        elif s["rule"] == "min":
            col["min"] = 0
        elif s["rule"] == "unique":
            col["unique"] = True
    updated = {"name": contract["name"], "columns": columns}
    if contract.get("cross_rules"):
        updated["cross_rules"] = [dict(r) for r in contract["cross_rules"]]
    if contract.get("expected_lists"):
        updated["expected_lists"] = {
            name: list(values)
            for name, values in contract["expected_lists"].items()
        }
    return updated, [s["label"] for s in picked]
