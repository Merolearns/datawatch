"""Builder prefill row builder (track NW).

Extracted verbatim from builder_forms.py: rebuilding builder
rows from a rejected form so edits are not lost. Leaf module:
imports only engine, never builder_forms, builder_routes or
app. builder_forms re-exports the name below identically, so
existing callers are unchanged. Patch targets: builder_routes
re-exports the name from builder_forms and app re-exports it
from builder_routes, while builder_new_routes holds a bound
import from builder_forms, so patch the namespace where the
caller looks the name up; patch builder_prefill only for
leaf-internal calls. Pinned by
tests/test_builder_prefill_nw.py.
"""

import engine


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
