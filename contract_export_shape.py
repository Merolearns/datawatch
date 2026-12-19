"""Contract export/import shape (track ML).

Extracted verbatim from builder_forms.py: the export format
marker, the import size cap, the exported column key list, and
the per-key keep rule that decides which column fields appear
in an exported contract. Leaf module: imports nothing, never
builder_forms, builder_routes, or app. builder_forms
re-exports every name below identically (and builder_routes,
contract_io_routes, dashboard_routes, and app re-export from
there), so existing callers are unchanged. Patch
contract_export_shape for leaf-internal behavior.
"""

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
