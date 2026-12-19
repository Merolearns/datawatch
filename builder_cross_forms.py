"""Cross-rule builder form helpers (track HD).

Cross-rule form parsing moved to builder_cross_parse.py in
track MI and the rule row/prefill builders live in
builder_rule_rows.py (track JJ); both are re-exported below.
Leaf module: imports nothing itself, never builder_forms,
builder_routes, or app. builder_forms re-exports every name
below identically, so existing callers are unchanged.
Patch target for the parser is builder_cross_parse;
for the row builders it is builder_rule_rows.
Pinned by tests/test_builder_cross_forms_hd.py.
"""

from builder_cross_parse import (  # noqa: F401  (re-exported)
    _parse_cross_rules_form,
)
from builder_rule_rows import (  # noqa: F401  (re-exported)
    _builder_rule_prefill,
    _rule_rows,
)
