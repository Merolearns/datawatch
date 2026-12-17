"""Warning acknowledgement creation (track FP acks split).

Extracted verbatim from acks.py: creating, listing, and
revoking warning acknowledgements, with the cross-rule
attribution helpers creation needs. acks re-exports every
name here so existing callers are unchanged; patch them in
this module, the canonical home. Leaf module: imports
ack_core, ack_matcher, audit, engine, timeutil, and the
standard library only.
"""

import json
from datetime import timedelta
from decimal import Decimal

import audit as _audit_module
import engine
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
_ACK_RULE_TO_SEVERITY_KIND = (
    _ack_core_module._ACK_RULE_TO_SEVERITY_KIND
)
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACK_MATERIALITY_PERCENT = (
    _ack_core_module.MAX_ACK_MATERIALITY_PERCENT
)
MAX_ACK_NOTE = _ack_core_module.MAX_ACK_NOTE
MAX_ACTIVE_ACKNOWLEDGEMENTS = (
    _ack_core_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
)
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
ACK_MATCHED_TREND_SHOW = _ack_core_module.ACK_MATCHED_TREND_SHOW
ACK_SNAPSHOT_HISTORY_SHOW = (
    _ack_core_module.ACK_SNAPSHOT_HISTORY_SHOW
)
_connect = _ack_core_module._connect
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
_owned_dataset = _ack_core_module._owned_dataset
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_utc_now = _ack_core_module._utc_now
ack_ceiling_for = _ack_core_module.ack_ceiling_for
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_review_paused = _ack_core_module.ack_review_paused

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active
_ack_status = _ack_matcher_module._ack_status


def _cross_rule_attributed_columns(rule):
    """Columns a rule's violations can be attributed to. Whole-file
    row-count rules attribute to no column (stored as empty). A
    sum-to-total-column rule attributes its blank/disagreeing total
    violations to the total column, the rest to the summed column."""
    kind = rule.get("kind")
    if kind == "date_order":
        return {rule.get("right")}
    if kind == "compare":
        return {rule.get("left")}
    if kind == "product":
        return {rule.get("result")}
    if kind in ("required_if", "total_band"):
        return {rule.get("column")}
    if kind == "balance":
        return {rule.get("left")}
    if kind == "group_count_band":
        return {rule.get("group_by")}
    if kind == "group_unique":
        # Row repeats attribute to the value column; missing or
        # unlisted expected groups attribute to the group column.
        return {rule.get("column"), rule.get("group_by")}
    if kind in ("sum_equals", "group_sum_equals"):
        columns = {rule.get("column")}
        if rule.get("expected_column"):
            columns.add(rule["expected_column"])
        if kind == "group_sum_equals":
            columns.add(rule.get("group_by"))
        return columns
    if kind == "row_count_band":
        return {""}
    return set()


def _warning_group_is_acknowledgeable(contract, column_name, rule):
    """True when (column, rule) can produce warnings under the
    current contract: a column rule whose effective severity is
    warning, or a warning cross-field rule attributed to the column.
    Errors cannot be acknowledged; fix the contract or the file."""
    if rule in engine.CROSS_RULE_KINDS:
        return any(
            isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and column_name in _cross_rule_attributed_columns(cross)
            for cross in contract.get("cross_rules") or []
        )
    kind = _ACK_RULE_TO_SEVERITY_KIND.get(rule)
    if kind is None:
        return False
    for column in contract.get("columns", []):
        if isinstance(column, dict) and column.get("name") == column_name:
            return engine.column_rule_severity(column, kind) == "warning"
    return False


def create_warning_acknowledgement(
    db_path, dataset_id, user_id, column_name, rule, value=None,
    note=None, scope="until_contract_change", run_id=None, now=None,
    group=None, rule_fingerprint=None, materiality_percent=None,
):
    """Acknowledge one warning group. value None acknowledges every
    value for the column and rule; a string acknowledges only that
    exact value. For grouped rules, group names one group whose
    warnings under the rule are covered (column_name is then the
    group-by column); group None covers the whole rule. Returns
    (ack_id, None) or (None, plain_error)."""
    if scope not in ACK_SCOPES:
        return None, "Pick how long the acknowledgement lasts."
    if not isinstance(column_name, str) or (
        not column_name and rule != "row_count_band"
    ):
        return None, "That warning group is not in the current contract."
    if value is not None and (
        not isinstance(value, str) or len(value) > 1000
    ):
        return None, "That warning value cannot be acknowledged."
    if group is not None and (
        not isinstance(group, str) or not group or len(group) > 1000
    ):
        return None, "That warning group cannot be acknowledged."
    if group is not None and rule not in engine.GROUP_KINDS:
        return None, (
            "Only grouped rules can be acknowledged for one "
            "group; this rule is acknowledged as a whole."
        )
    note = (note or "").strip() or None
    if note is not None and len(note) > MAX_ACK_NOTE:
        return None, f"Notes can have up to {MAX_ACK_NOTE} characters."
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
            return None, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}."
            )
        if rule not in NUMERIC_AGGREGATE_RULES:
            return None, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    # next_delivery also gets a 30-day backstop: if no delivery
    # arrives, the acknowledgement lapses instead of applying
    # unexpectedly months later.
    expires_at = (
        (now_dt + timedelta(days=30)).isoformat()
        if scope in ("days_30", "next_delivery")
        else None
    )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        contract = json.loads(row["contract_json"])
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
            return None, (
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
            return None, (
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
                        latest["id"], rule, column_name, group,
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
                        latest["id"], column_name, column_name, rule,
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
                        latest["id"], rule,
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
        existing = conn.execute(
            "SELECT * FROM warning_acknowledgements WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
        active = [
            ack for ack in existing
            if _ack_is_active(
                ack, row["current_contract_version_id"], now_iso
            )
        ]
        if len(active) >= MAX_ACTIVE_ACKNOWLEDGEMENTS:
            return None, (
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
                    return None, (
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
                    return None, (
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
                return None, "That warning is already acknowledged."
            if ack["value"] is None or value is None:
                return None, (
                    "An overlapping acknowledgement already covers "
                    "part of that warning group. Revoke it first."
                )
        ack_id = conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, contract_version_id, column_name, rule,"
            "  value, note, scope, expires_at, created_by_user_id,"
            "  created_at, observed_count, ceiling, group_value,"
            "  rule_fingerprint, observed_deviation, deviation_bound,"
            "  deviation_bounds_by_group, materiality_percent)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?)",
            (
                dataset_id,
                row["current_contract_version_id"],
                column_name,
                rule,
                value,
                note,
                scope,
                expires_at,
                user_id,
                now_iso,
                observed_count,
                ceiling,
                group,
                rule_fingerprint,
                (
                    _decimal_text(observed_deviation)
                    if observed_deviation is not None else None
                ),
                (
                    _decimal_text(deviation_bound)
                    if deviation_bound is not None else None
                ),
                (
                    _deviation_bounds_by_group_text(
                        deviation_bounds_by_group
                    )
                    if deviation_bounds_by_group else None
                ),
                (
                    _decimal_text(materiality)
                    if materiality is not None else None
                ),
            ),
        ).lastrowid
        _audit(
            conn,
            "warning_acknowledged",
            "Warning group acknowledged",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=scope,
            value_specific=value is not None,
            group_specific=group is not None,
            has_note=note is not None,
            observed_count=observed_count,
            ceiling=ceiling,
            deviation_bounded=deviation_bound is not None,
            materiality_set=materiality is not None,
        )
        return ack_id, None


def list_warning_acknowledgements(db_path, dataset_id, user_id, now=None):
    """Newest first, each with a plain status word, or None when the
    user does not own the dataset."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? ORDER BY id DESC LIMIT 100",
            (dataset_id,),
        ).fetchall()
    trend = {}
    if rows:
        with _connect(db_path) as conn:
            history = conn.execute(
                "SELECT acknowledgement_id, matched_count"
                " FROM ack_matched_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history:
            bucket = trend.setdefault(item["acknowledgement_id"], [])
            if len(bucket) < ACK_MATCHED_TREND_SHOW:
                bucket.append(item["matched_count"])
    snapshot_history = {}
    snapshot_history_total = {}
    if rows:
        with _connect(db_path) as conn:
            history_rows = conn.execute(
                "SELECT acknowledgement_id, kind, event,"
                " basis_json, window_days, operative_date,"
                " created_at FROM ack_snapshot_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history_rows:
            snapshot_history_total[item["acknowledgement_id"]] = (
                snapshot_history_total.get(
                    item["acknowledgement_id"], 0
                ) + 1
            )
            bucket = snapshot_history.setdefault(
                item["acknowledgement_id"], []
            )
            if len(bucket) < ACK_SNAPSHOT_HISTORY_SHOW:
                bucket.append({
                    "kind": item["kind"],
                    "event": item["event"],
                    "basis": _parse_cadence_basis(
                        item["basis_json"]
                    ),
                    "window_days": item["window_days"],
                    "operative_date": item["operative_date"],
                    "created_at": item["created_at"],
                })
    result = []
    for ack in rows:
        entry = dict(ack)
        entry["status"] = _ack_status(
            ack, row["current_contract_version_id"], now_iso
        )
        entry["active"] = entry["status"] == "active"
        entry["near_ceiling"] = bool(
            entry["active"] and ack_near_ceiling(entry)
        )
        entry["provisional"] = bool(
            entry["active"]
            and entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        entry["review_paused"] = bool(
            entry["active"]
            and ack_review_paused(entry, now_iso)
        )
        entry["legacy"] = ack_is_legacy(entry)
        entry["provisional_basis"] = _parse_cadence_basis(
            entry.get("provisional_basis")
        )
        entry["review_basis"] = _parse_cadence_basis(
            entry.get("review_basis")
        )
        # Last deliveries matched volume, oldest first, as plain
        # numbers. Acknowledgements from before the history fall
        # back to their latest matched count alone.
        matched_trend = list(reversed(trend.get(entry["id"], [])))
        if not matched_trend and entry.get("last_matched_count") is not None:
            matched_trend = [entry["last_matched_count"]]
        entry["matched_trend"] = matched_trend
        entry["snapshot_history"] = snapshot_history.get(
            entry["id"], []
        )
        entry["snapshot_history_total"] = (
            snapshot_history_total.get(entry["id"], 0)
        )
        result.append(entry)
    return result


def revoke_warning_acknowledgement(db_path, ack_id, dataset_id, user_id):
    """Owner only. Returns True when an active acknowledgement was
    revoked; the warning counts again from the next run."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET revoked_at = ?"
            " WHERE id = ? AND dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL",
            (_utc_now(), ack_id, dataset_id),
        )
        if cur.rowcount == 0:
            return False
        _audit(
            conn,
            "warning_acknowledgement_revoked",
            "Warning acknowledgement revoked",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
        )
        return True
