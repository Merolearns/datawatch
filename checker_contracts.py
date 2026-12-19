"""Template and example contract builders for the public checker.

These builders moved verbatim from checker.py. They turn a vendor
template or a fictional example into a fresh column contract that
callers can save or check against. checker re-exports every name
identically, so existing callers are unchanged. Patch the builders
here in checker_contracts, not through checker.
"""

import examples as _examples
from checker_templates import TEMPLATES

# Example contracts (examples.py): fictional recurring files with no
# vendor standard. The same object checker exposes as EXAMPLES.
EXAMPLES = _examples.EXAMPLES


def template_required_columns(slug):
    """Copies of the columns the vendor requires, in template order.

    A column counts as required when the template marks it must-have
    (the column has to be present in the file) or required on every
    row. Returns None for an unknown slug and an empty list when the
    vendor requires no single column (Klaviyo accepts any one
    identifier column, so there is no honest required-only set).
    """
    tpl = TEMPLATES.get(slug)
    if tpl is None:
        return None
    must_have = tpl.get("must_have") or set()
    return [
        dict(column)
        for column in tpl["columns"]
        if column["name"] in must_have or column.get("required")
    ]


def template_contract(slug, variant="full"):
    """A fresh copy of a template's column contract, or None.

    This is the column-rule contract only. A template's cross-row checks
    (journal balance, variant rows, and similar vendor rules) run in the
    free checker and are not part of a saved recurring contract.

    variant="full" keeps every documented column. variant="required"
    keeps only the columns the vendor requires (see
    template_required_columns), so a first run does not flood
    missing-column errors for optional columns the delivery never
    includes; optional columns can be added later by editing. The
    required variant returns None when the vendor requires no single
    column, so callers never save an empty contract.
    """
    tpl = TEMPLATES.get(slug)
    if tpl is None:
        return None
    if variant == "required":
        columns = template_required_columns(slug)
        if not columns:
            return None
    elif variant == "full":
        columns = [dict(column) for column in tpl["columns"]]
    else:
        return None
    return {
        "name": tpl["name"],
        "columns": columns,
    }


def example_contract(slug):
    """A fresh copy of an example's full column contract, or None."""
    ex = EXAMPLES.get(slug)
    if ex is None:
        return None
    # The saved dataset keeps the example label so nobody later
    # mistakes the invented rules for an agreed standard.
    contract = {
        "name": ex["name"] + " (example)",
        "columns": [dict(c) for c in ex["columns"]],
    }
    if ex.get("cross_rules"):
        contract["cross_rules"] = [dict(r) for r in ex["cross_rules"]]
    return contract


def _entry(slug):
    """The template or example behind a checker slug, or None."""
    return TEMPLATES.get(slug) or EXAMPLES.get(slug)
