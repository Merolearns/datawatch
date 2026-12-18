"""Warning acknowledgement creation sections (track IZ).

Section helpers for create_warning_acknowledgement, extracted
from ack_create.py: request validation, rule binding,
observed volume, deviation bounds, and the overlap check.
ack_create re-exports every name here so existing callers are
unchanged; patch section helpers in this module, the
canonical home. Leaf module: imports ack_attribution,
ack_core, ack_matcher, engine, and the standard library
only; never imports ack_create, acks, or store.
"""

import json
from decimal import Decimal

import engine

import ack_core as _ack_core_module
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACK_MATERIALITY_PERCENT = (
    _ack_core_module.MAX_ACK_MATERIALITY_PERCENT
)
MAX_ACK_NOTE = _ack_core_module.MAX_ACK_NOTE
MAX_ACTIVE_ACKNOWLEDGEMENTS = (
    _ack_core_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
)
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
ack_ceiling_for = _ack_core_module.ack_ceiling_for
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active

import ack_attribution as _ack_attribution_module
_cross_rule_attributed_columns = (
    _ack_attribution_module._cross_rule_attributed_columns
)
_warning_group_is_acknowledgeable = (
    _ack_attribution_module._warning_group_is_acknowledgeable
)


def _validate_ack_request(
    column_name, rule, value, group, note, scope,
    materiality_percent,
):
    """Validate one acknowledgement request before any database
    work. Returns (note, materiality, plain_error)."""
    if scope not in ACK_SCOPES:
        return None, None, "Pick how long the acknowledgement lasts."
    if not isinstance(column_name, str) or (
        not column_name and rule != "row_count_band"
    ):
        return None, None, "That warning group is not in the current contract."
    if value is not None and (
        not isinstance(value, str) or len(value) > 1000
    ):
        return None, None, "That warning value cannot be acknowledged."
    if group is not None and (
        not isinstance(group, str) or not group or len(group) > 1000
    ):
        return None, None, "That warning group cannot be acknowledged."
    if group is not None and rule not in engine.GROUP_KINDS:
        return None, None, (
            "Only grouped rules can be acknowledged for one "
            "group; this rule is acknowledged as a whole."
        )
    note = (note or "").strip() or None
    if note is not None and len(note) > MAX_ACK_NOTE:
        return None, None, f"Notes can have up to {MAX_ACK_NOTE} characters."
    materiality = None
    if materiality_percent is not None and str(
        materiality_percent
    ).strip() != "":
        materiality = _decimal_or_none(materiality_percent)
        if (
            materiality is None
            or materiality <= 0
            or materiality > MAX_ACK_MATERIALITY_PERCENT
        ):
            return None, None, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}."
            )
        if rule not in NUMERIC_AGGREGATE_RULES:
            return None, None, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
    return note, materiality, None


def _bind_ack_rule(
    contract, column_name, rule, value, group, rule_fingerprint,
):
    """Check the warning group is acknowledgeable under the
    contract and bind cross rules to one rule instance.
    Returns (rule_fingerprint, plain_error)."""
    if group is not None:
        acknowledgeable = any(
            isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and cross.get("group_by") == column_name
            for cross in contract.get("cross_rules") or []
        )
    else:
        acknowledgeable = _warning_group_is_acknowledgeable(
            contract, column_name, rule
        )
    if not acknowledgeable:
        return None, (
            "Only warnings can be acknowledged. That column and "
            "rule do not produce warnings under the current "
            "contract."
        )
    if rule in engine.CROSS_RULE_KINDS:
        # Bind to one rule instance. The dataset page passes
        # the fingerprint of the rule that fired; without one,
        # derive it when exactly one warning rule matches, and
        # refuse to guess between distinct rules.
        candidates = [
            cross for cross in contract.get("cross_rules") or []
            if isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and (
                cross.get("group_by") == column_name
                if group is not None
                else column_name
                in _cross_rule_attributed_columns(cross)
            )
        ]
        fingerprints = {
            engine.cross_rule_fingerprint(cross)
            for cross in candidates
        }
        if rule_fingerprint is not None:
            if rule_fingerprint not in fingerprints:
                return None, (
                    "That warning rule is not in the current "
                    "contract."
                )
        elif len(fingerprints) == 1:
            rule_fingerprint = fingerprints.pop()
        elif len(fingerprints) > 1:
            return None, (
                "More than one rule matches that warning; "
                "acknowledge it from the latest run list so "
                "the exact rule is recorded."
            )
    if rule in engine.CROSS_RULE_KINDS and value is not None:
        # A cross-field failure is a combination of columns; the
        # attributed column value alone does not identify it, so
        # cross-field acknowledgements cover the whole rule, or
        # one named group for grouped rules.
        return None, (
            "Cross-field warnings are acknowledged for the whole "
            "rule, or one group for grouped rules, not one "
            "value."
        )
    return rule_fingerprint, None


def _observed_ack_volume(
    conn, dataset_id, run_id, column_name, rule, value, group,
    rule_fingerprint,
):
    """Confirm the warning was observed on the latest run and
    measure its volume. Returns (latest_run_id,
    observed_count, ceiling, plain_error)."""
    # The group must have been observed on the latest run:
    # pre-acknowledging unseen warnings would let a contract
    # pass sight unseen.
    latest = conn.execute(
        "SELECT id, violation_metadata_json FROM runs"
        " WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()
    if latest is None or (run_id is not None and latest["id"] != run_id):
        return None, None, None, (
            "A newer run has arrived since this warning list. "
            "Review the latest run before acknowledging."
        )
    if group is not None:
        observed_count = conn.execute(
            "SELECT COUNT(*) FROM violations WHERE run_id = ?"
            " AND rule = ? AND severity = 'warning'"
            " AND group_by = ? AND group_value = ?"
            " AND (? IS NULL OR rule_fingerprint = ?)",
            (
                latest["id"], rule, column_name, group,
                rule_fingerprint, rule_fingerprint,
            ),
        ).fetchone()[0]
    else:
        observed_count = conn.execute(
            "SELECT COUNT(*) FROM violations WHERE run_id = ?"
            " AND (column_name = ?"
            "      OR (? = '' AND column_name IS NULL))"
            " AND rule = ?"
            " AND severity = 'warning'"
            " AND (? IS NULL OR value = ?)"
            " AND (? IS NULL OR rule_fingerprint = ?)",
            (
                latest["id"], column_name, column_name, rule,
                value, value, rule_fingerprint, rule_fingerprint,
            ),
        ).fetchone()[0]
    if not observed_count:
        return None, None, None, (
            "That warning was not on the latest run, so it "
            "cannot be acknowledged yet."
        )
    # Growth guard volume: the count on the run the owner
    # reviewed. The retained violation list is capped, so for
    # an all-values acknowledgement use the run's exact group
    # summary when it is larger; a value-specific count can
    # still understate a truncated group, which the ceiling
    # headroom and the raise control cover.
    if (
        value is None and group is None
        and latest["violation_metadata_json"]
    ):
        try:
            summary = json.loads(
                latest["violation_metadata_json"]
            ).get("violations_summary", [])
        except ValueError:
            summary = []
        exact = sum(
            group.get("count", 0)
            for group in summary
            if group.get("rule") == rule
            and group.get("severity") == "warning"
            and (group.get("column") or "") == column_name
        )
        observed_count = max(observed_count, exact)
    ceiling = ack_ceiling_for(observed_count)
    return latest["id"], observed_count, ceiling, None


def _ack_deviation_bounds(
    conn, latest_id, column_name, rule, group, rule_fingerprint,
):
    """Deviation bound for numeric aggregate rules from the
    reviewed run. Returns (observed_deviation,
    deviation_bound, deviation_bounds_by_group)."""
    # Deviation bound for numeric aggregate rules: the largest
    # deviation on the reviewed run, or zero when the failure
    # carried no numeric distance. The retained list is
    # capped, but aggregate rules fire once per rule or group,
    # so their deviations are never crowded out by row volume
    # in practice; a truncated list understates at worst and
    # the bound headroom plus raise control cover it.
    observed_deviation = None
    deviation_bound = None
    deviation_bounds_by_group = None
    if rule in NUMERIC_AGGREGATE_RULES:
        if group is not None:
            deviation_rows = conn.execute(
                "SELECT deviation, group_value FROM violations"
                " WHERE run_id = ? AND rule = ?"
                " AND severity = 'warning'"
                " AND group_by = ? AND group_value = ?"
                " AND (? IS NULL OR rule_fingerprint = ?)"
                " AND deviation IS NOT NULL",
                (
                    latest_id, rule, column_name, group,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchall()
        else:
            deviation_rows = conn.execute(
                "SELECT deviation, group_value FROM violations"
                " WHERE run_id = ?"
                " AND (column_name = ?"
                "      OR (? = '' AND column_name IS NULL))"
                " AND rule = ? AND severity = 'warning'"
                " AND (? IS NULL OR rule_fingerprint = ?)",
                (
                    latest_id, column_name, column_name, rule,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchall()
        deviations = [
            number for number in (
                _decimal_or_none(row["deviation"])
                for row in deviation_rows
            ) if number is not None
        ]
        observed_deviation = max(
            deviations, key=abs, default=Decimal(0)
        )
        deviation_bound = ack_deviation_bound_for(
            abs(observed_deviation)
        )
        if group is None and rule == "group_sum_equals":
            # Group failures attribute to different columns
            # (summed, subtotal, group-by), so read every
            # warning this rule fired on the reviewed run.
            deviation_rows = conn.execute(
                "SELECT deviation, group_value FROM violations"
                " WHERE run_id = ? AND rule = ?"
                " AND severity = 'warning'"
                " AND (? IS NULL OR rule_fingerprint = ?)",
                (
                    latest_id, rule,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchall()
            deviations = [
                number for number in (
                    _decimal_or_none(row["deviation"])
                    for row in deviation_rows
                ) if number is not None
            ]
            observed_deviation = max(
                deviations, key=abs, default=Decimal(0)
            )
            deviation_bound = ack_deviation_bound_for(
                abs(observed_deviation)
            )
            # Per-group bounds: each observed group keeps its
            # own accepted deviation. A group that only
            # failed without a numeric deviation records
            # zero, like the whole-rule case. Groups never
            # observed get the floor bound only at match
            # time, so one group's fortune never funds
            # another group's.
            per_group = {}
            for dev_row in deviation_rows:
                name = dev_row["group_value"]
                if name is None:
                    continue
                number = _decimal_or_none(
                    dev_row["deviation"]
                )
                current = per_group.get(name)
                if current is None or (
                    number is not None
                    and abs(number) > abs(current)
                ):
                    per_group[name] = (
                        number if number is not None
                        else Decimal(0)
                    )
            deviation_bounds_by_group = {
                name: (
                    observed,
                    ack_deviation_bound_for(abs(observed)),
                )
                for name, observed in per_group.items()
            }
    return (
        observed_deviation, deviation_bound,
        deviation_bounds_by_group,
    )


def _ack_overlap_error(
    conn, dataset_id, contract_version_id, now_iso,
    column_name, rule, value, group, rule_fingerprint,
):
    """Refuse when the active acknowledgement cap is reached or
    an active acknowledgement already overlaps. Returns a
    plain error or None."""
    existing = conn.execute(
        "SELECT * FROM warning_acknowledgements WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchall()
    active = [
        ack for ack in existing
        if _ack_is_active(
            ack, contract_version_id, now_iso
        )
    ]
    if len(active) >= MAX_ACTIVE_ACKNOWLEDGEMENTS:
        return (
            "This dataset already has "
            f"{MAX_ACTIVE_ACKNOWLEDGEMENTS} active warning "
            "acknowledgements. Revoke one first."
        )
    for ack in active:
        if ack["rule"] != rule:
            continue
        if (
            ack["rule_fingerprint"] is not None
            and rule_fingerprint is not None
            and ack["rule_fingerprint"] != rule_fingerprint
        ):
            continue
        ack_group = ack["group_value"]
        if group is not None or ack_group is not None:
            # A per-group acknowledgement covers that group's
            # warnings under the rule however they are
            # attributed, so it overlaps a whole-rule
            # acknowledgement for the same rule and a
            # per-group one for the same group. Different
            # groups never overlap.
            if group is not None and ack_group == group:
                return (
                    "That group's warnings are already "
                    "acknowledged."
                )
            if group is None or ack_group is None:
                existing_scope = (
                    f"group {ack['column_name']} "
                    f"{ack_group!r} only"
                    if ack_group is not None
                    else "the whole rule"
                )
                return (
                    "An overlapping acknowledgement already "
                    f"covers part of that warning group "
                    f"({ack['column_name']} {rule}, "
                    f"{existing_scope}). Revoke it in the "
                    "acknowledgements list below first."
                )
            continue
        if ack["column_name"] != column_name:
            continue
        if ack["value"] == value:
            return "That warning is already acknowledged."
        if ack["value"] is None or value is None:
            return (
                "An overlapping acknowledgement already covers "
                "part of that warning group. Revoke it first."
            )
    return None
