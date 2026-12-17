"""Cross-rule constants and core helpers (track FU).

Extracted verbatim from cross_rules.py: rule kind and cap
constants, semantic fingerprinting, rule column listing, and
expected-group list resolution. cross_rules re-exports every
name here so existing callers are unchanged. Constants have
one source of truth in this module. Patch cross_core for
internal calls.
"""

import hashlib
import json

from primitives import _semantic_number


MAX_ALLOWED_VALUE = 200
SEVERITIES = frozenset(("error", "warning"))

# quantity times price equals line total, a column required when
# another holds a value) and aggregate checks over the whole file
# (line items sum to the invoice total, debits balance credits, the
# total or row count stays in an expected band, a key repeats only
# across groups, each group's lines sum to its subtotal). Sum,
# balance, and total-band rules can count only rows matching a
# filter (paid invoices only). A small fixed set, no expression
# language. They live under the contract's "cross_rules" key,
# omitted when empty so rule-free contracts keep their exact shape.
MAX_CROSS_RULES = 20
CROSS_RULE_KINDS = frozenset((
    "date_order", "compare", "product", "required_if",
    "sum_equals", "balance", "total_band", "row_count_band",
    "group_unique", "group_sum_equals", "group_count_band",
))
# Kinds that accept an optional row filter (filter_column plus
# filter_values): only matching rows count toward the aggregate.
FILTERABLE_KINDS = frozenset((
    "sum_equals", "balance", "total_band",
    "group_unique", "group_sum_equals", "group_count_band",
))
MAX_FILTER_VALUES = 10
# Group kinds that accept an expected-group list: groups that must
# arrive in every delivery, so a missing location or account flags
# instead of passing silently. Strict mode also flags groups that
# arrive without being listed.
GROUP_KINDS = frozenset((
    "group_unique", "group_sum_equals", "group_count_band",
))
MAX_EXPECTED_GROUPS = 200
# Named expected lists live on the contract under "expected_lists"
# (name to values) so several grouped rules share one list and the
# values cannot drift apart rule by rule. A rule references a list
# with "expected_list" instead of embedding "expected_groups";
# embedded lists keep working. Editing a list is a contract change
# like any other: new version, acknowledgements reactivated.
MAX_EXPECTED_LISTS = 20
MAX_EXPECTED_LIST_NAME = 64
# Failing groups each produce a violation so error counts stay
# exact against the per-group check count; the retained-violation
# cap bounds how many are listed, with truncation disclosed.
COMPARE_OPS = frozenset(("lte", "gte", "eq"))
MAX_TOLERANCE = 1_000_000_000
# Aggregate constants (expected totals, band bounds) stay under the
# exact-integer limit of a JSON number, so a saved rule means the
# same total after every round-trip.
MAX_AGGREGATE_VALUE = 10 ** 15


def _semantic_cross_rule(rule):
    """One cross-field rule with explicit defaults dropped and
    unordered lists sorted."""
    if not isinstance(rule, dict):
        return rule
    result = {}
    for key, value in rule.items():
        if key.startswith("_"):
            # Judging-only attachments (rename aliases) are not
            # contract content and never change rule identity.
            continue
        if key == "severity" and value == "error":
            continue
        if key in ("tolerance", "relative_tolerance") and (
            value is None or value == 0
        ):
            continue
        if key == "strict_groups" and value is not True:
            continue
        if key in (
            "expected", "expected_column", "filter_column",
            "filter_values", "expected_groups", "min", "max",
            "min_rows", "max_rows",
        ) and value is None:
            continue
        if key in ("filter_values", "expected_groups") and isinstance(
            value, list
        ):
            value = sorted(set(value))
        if key in (
            "expected", "min", "max", "tolerance",
            "relative_tolerance",
        ):
            value = _semantic_number(value)
        result[key] = value
    return result


def cross_rule_fingerprint(rule):
    """Stable identity for one cross-field rule instance: every
    parameter that changes what it checks, severity excluded
    (severity is bound by the contract version). Acknowledgements
    key to this so accepting one rule's warnings never suppresses
    a different rule that shares its kind and columns."""
    normalized = _semantic_cross_rule(
        {k: v for k, v in (rule or {}).items() if k != "severity"}
    )
    canonical = json.dumps(
        normalized, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


class _RuleViolations:
    """Violation sink stamping one rule's fingerprint."""

    def __init__(self, sink, fingerprint):
        self._sink = sink
        self._fingerprint = fingerprint

    def append(self, violation):
        violation["rule_fingerprint"] = self._fingerprint
        self._sink.append(violation)


def cross_rule_columns(rule):
    """Column names a cross-field rule references, in reading order."""
    kind = rule.get("kind") if isinstance(rule, dict) else None
    if kind in ("date_order", "compare"):
        return [rule.get("left"), rule.get("right")]
    if kind == "product":
        return [rule.get("left"), rule.get("right"), rule.get("result")]
    if kind == "required_if":
        return [rule.get("when_column"), rule.get("column")]
    if kind == "sum_equals":
        names = [rule.get("column")]
        if rule.get("expected_column") is not None:
            names.append(rule.get("expected_column"))
    elif kind == "total_band":
        names = [rule.get("column")]
    elif kind == "balance":
        names = [rule.get("left"), rule.get("right")]
    elif kind == "group_unique":
        names = [rule.get("column"), rule.get("group_by")]
    elif kind == "group_sum_equals":
        names = [rule.get("column"), rule.get("group_by")]
        if rule.get("expected_column") is not None:
            names.append(rule.get("expected_column"))
    elif kind == "group_count_band":
        names = [rule.get("group_by")]
    else:
        return []
    if rule.get("filter_column") is not None:
        names.append(rule.get("filter_column"))
    return names



def expected_group_values(contract, rule):
    """The expected groups a rule checks: its embedded list, or the
    named contract list it references. Empty when the rule expects
    nothing or the reference dangles (validation rejects dangling
    references at save; evaluation stays silent rather than crash
    on a legacy contract)."""
    embedded = rule.get("expected_groups")
    if embedded:
        return list(embedded)
    name = rule.get("expected_list")
    lists = (contract or {}).get("expected_lists")
    if isinstance(name, str) and isinstance(lists, dict):
        values = lists.get(name)
        if isinstance(values, list):
            return list(values)
    return []


def materialize_expected_list(contract, rule):
    """Rule copy with a named-list reference resolved to values.

    Evaluation and presence checks work on values; the reference
    stays in the saved contract so one list edit reaches every
    rule that names it.
    """
    if not rule.get("expected_list"):
        return rule
    resolved = dict(rule)
    resolved["expected_groups"] = expected_group_values(contract, rule)
    return resolved

