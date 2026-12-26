"""Gusto template checks for the free checker (track TH).

The Gusto team member template extra row checks. Extracted from
checker_templates_items, which re-exports the name here so
existing callers are unchanged. Patch guidance, stated exactly:
patch _gusto_checks here for the body itself, but patching this
leaf's attribute does not rebind checker_templates_items, the
facades, or the registry entry, which hold their own binding to
this function object; patching the name on
checker_templates_items replaces only that facade attribute and
does not rebind this leaf. A caller must patch at the exact
attribute its call path looks up. The shared template helpers
(_violation, _parses) stay in checker_templates_items, their
canonical home, and are resolved through that module object at
call time (the import sits below the function definition; do
not move it), so patching them on checker_templates_items
governs this leaf exactly as before; this leaf binds no helper
names of its own, so patching same-named helpers here has no
effect. The Gusto registry entry stays in
checker_templates_items and binds this function object, so the
entry is unchanged. The moved function pickles under this
module path; old pickles resolve through the items re-export.
No application code reads __module__ at runtime or reloads
modules (grep-verified); importlib.reload of either module is
not supported, as it would split the shared identity.
"""


def _gusto_checks(rows, out=None):
    out = [] if out is None else out
    seen = {}
    for i, row in enumerate(rows, 1):
        date = row.get("Start date", "").strip()
        if date and not any(
            _items._parses(date, fmt) for fmt in ("%m/%d/%Y", "%Y/%m/%d")
        ):
            out.append(
                _items._violation(
                    i,
                    "Start date",
                    "gusto_start_date",
                    "Start date must be MM/DD/YYYY or YYYY/MM/DD",
                    date,
                )
            )
        email = row.get("Email", "").strip().casefold()
        if email:
            if email in seen:
                out.append(
                    _items._violation(
                        i,
                        "Email",
                        "gusto_duplicate_email",
                        "Duplicate email in this file",
                        email,
                    )
                )
            seen[email] = i
    return out, len(rows) * 2


import checker_templates_items as _items  # noqa: E402  (call-time resolution; do not move)
