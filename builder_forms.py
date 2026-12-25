"""Dataset builder form helpers (track FA).

Extracted verbatim from builder_routes.py: contract form
parsing. Expected-list form helpers live in
builder_list_forms.py (track KN), cross-rule form parsing in
builder_cross_forms.py, the builder prefill row builder
in builder_prefill.py (track NW), and the contract form
parser itself in builder_contract_parse.py (track SO); all
are re-exported below. Leaf module: imports only math
and engine (both kept as retained namespace, as before),
never builder_routes or app. builder_routes
re-exports every name below identically, so existing callers
(including the app.py re-exports for the trust route) are
unchanged. Pinned by tests/test_builder_split_fa.py.
"""

import math  # noqa: F401  (retained namespace)

import engine  # noqa: F401  (retained namespace)
from builder_contract_parse import (  # noqa: F401  (re-exported)
    _parse_contract_form,
    _to_limit,
)
from builder_cross_forms import (  # noqa: F401  (re-exported)
    _builder_rule_prefill,
    _parse_cross_rules_form,
    _rule_rows,
)
from builder_list_forms import (  # noqa: F401  (re-exported)
    _builder_list_prefill,
    _list_rows,
    _parse_expected_lists_form,
)
from builder_prefill import _builder_prefill  # noqa: F401  (re-exported)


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
