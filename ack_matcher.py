"""Warning acknowledgement matcher (track FL acks split).

Extracted verbatim from acks.py: which acknowledgements are in
force for a run, and the matcher that applies them to a delivery's
warnings. acks re-exports every name here so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_core, timeutil, and the standard library
only.
"""

from decimal import Decimal, localcontext

import timeutil

import ack_core as _ack_core_module
ACK_DEVIATION_FLOOR = _ack_core_module.ACK_DEVIATION_FLOOR
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_connect = _ack_core_module._connect
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)
ack_review_paused = _ack_core_module.ack_review_paused


def _ack_status(row, current_version_id, now_iso):
    if row["revoked_at"]:
        return "revoked"
    if row["consumed_at"]:
        return "used"
    if row["contract_version_id"] != current_version_id:
        return "contract changed"
    if row["expires_at"] and row["expires_at"] <= now_iso:
        return "expired"
    return "active"

def _ack_is_active(row, current_version_id, now_iso):
    return _ack_status(row, current_version_id, now_iso) == "active"

def active_warning_acknowledgements(
    db_path, dataset_id, contract_version_id, now=None,
    source=None,
):
    """Acknowledgements in force for a run pinned to this contract
    version: not revoked, not consumed, not expired, and made under
    the same contract version (a contract change reactivates).

    A legacy acknowledgement past its forced-review deadline
    pauses: scheduled re-checks no longer apply it, so those
    warnings resurface. A real delivery (manual, API, or URL
    fetch) still applies it under the old unlimited terms and
    backfills the standard guards, which is one of the two
    ways out of the pause; setting explicit limits is the
    other. Provisional backfilled guards are flagged on the
    entry so excess wording can say the limits are
    provisional."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
    result = []
    for row in rows:
        if not _ack_is_active(row, contract_version_id, now_iso):
            continue
        entry = dict(row)
        entry["provisional"] = bool(
            entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        if ack_review_paused(entry, now_iso) and source not in (
            "manual", "api", "url",
        ):
            continue
        result.append(entry)
    return result

def warning_acknowledgement_matcher(
    acknowledgements, aggregate_cap=None,
    aggregate_deviation_cap=None, slot_queue_times=None,
):
    """Engine matcher (column, rule, value, group, group_by) ->
    bool. A value-specific acknowledgement matches only that exact
    value; a value-free one matches every value for the column and
    rule. A per-group acknowledgement matches that named group's
    warnings under the grouped rule however they are attributed,
    and no other group's.

    Growth guard: each acknowledgement covers up to its ceiling of
    matching warnings in one delivery, in the order validation
    reports them. Matches past the ceiling return False, so they
    count as ordinary unacknowledged warnings for that run, and
    are tallied on matcher.excess for disclosure. A NULL ceiling
    (acknowledgements made before the guard) is unlimited. One
    matcher serves one validation; counts never carry across runs.

    Two more guards share the excess tally, each tallied apart so
    disclosure can name the guard that fired. Deviation bound: a
    numeric aggregate acknowledgement covers only deviations up
    to its bound; a larger deviation, or a failure with no
    numeric deviation under a bounded acknowledgement, counts
    again. Aggregate cap: total acknowledged warnings in the
    delivery stop at the dataset cap, so many per-group
    ceilings cannot multiply into unbounded cover. Streaming
    credits in validation order, then finalize() reassigns cap
    credit fairly: each acknowledgement's reviewed volume is
    reserved first and shared headroom is split in proportion
    to growth past reviewed volume, so excess is attributed to
    the acknowledgements that grew, independent of row or rule
    order. Each excess warning carries exactly one reason:
    ceiling, then deviation, then aggregate cap, then the
    aggregate deviation cap, in that precedence.
    Per-acknowledgement reasons land on
    ack_info[id]["excess_reasons"]. The aggregate deviation
    cap bounds total acknowledged absolute deviation across
    numeric aggregate acknowledgements; finalize() demotes
    the largest credited deviations first, so attribution does
    not depend on validation order. Excess from an
    acknowledgement whose backfilled guards are still
    provisional is tallied apart, so alert and run wording can
    say the limits are provisional.

    A whole-rule group-sum acknowledgement with per-group
    bounds judges each group against its own bound; a group
    never observed when the acknowledgement was made gets the
    floor bound only. An owner-set materiality percentage of
    the expected total widens the bound when it is larger.
    Legacy acknowledgements (no ceiling, or a numeric rule
    with no deviation bound) match unlimited on this delivery
    and record what they matched on ack_info, so the caller
    can backfill the standard guards for the next delivery.
    """
    groups = {}
    group_entries = {}
    ack_info = {}
    for ack in acknowledgements:
        # Whole-file acknowledgements store an empty column; their
        # violations carry no column at all.
        column = ack["column_name"] or None
        entry = {
            "id": ack["id"],
            "column": column,
            "rule": ack["rule"],
            "value": ack["value"],
            "group": ack.get("group_value"),
            "group_by": (
                ack["column_name"]
                if ack.get("group_value") is not None else None
            ),
            "rule_fingerprint": ack.get("rule_fingerprint"),
            "ceiling": ack.get("ceiling"),
            "observed_count": ack.get("observed_count"),
            "deviation_bound": ack.get("deviation_bound"),
            "observed_deviation": ack.get("observed_deviation"),
            "deviation_bounds_by_group": (
                _parse_deviation_bounds_by_group(
                    ack.get("deviation_bounds_by_group")
                )
            ),
            "materiality_percent": ack.get(
                "materiality_percent"
            ),
            "legacy": (
                ack.get("ceiling") is None
                or ack.get("observed_count") is None
                or (
                    ack["rule"] in NUMERIC_AGGREGATE_RULES
                    and ack.get("deviation_bound") is None
                )
            ),
            "backfill_deviations": {},
            "provisional": bool(ack.get("provisional")),
            "refill_credited_at": ack.get("last_refill_at") or "",
            "ack_created_at": ack.get("created_at") or "",
            "matched": 0,
            "excess_reasons": {},
            # Every guard that demonstrably fired on an excess
            # warning; excess_reasons keeps the single
            # precedence winner for the counters, guard_reasons
            # discloses the rest so simultaneous violations
            # are not hidden behind the winner.
            "guard_reasons": {},
        }
        if entry["group"] is not None:
            group_entries.setdefault(
                (entry["group_by"], ack["rule"], entry["group"]), []
            ).append(entry)
        else:
            groups.setdefault((column, ack["rule"]), []).append(entry)
        ack_info[ack["id"]] = entry

    credited_keys = {}
    aggregate_excess_keys = {}
    # Absolute deviation per candidate key, for the aggregate
    # deviation cap finalize pass.
    deviation_by_key = {}

    def _excess(entry, reason, key=None, also=()):
        matches.excess += 1
        matches.excess_by_ack[entry["id"]] = (
            matches.excess_by_ack.get(entry["id"], 0) + 1
        )
        reasons = entry["excess_reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
        guards = entry["guard_reasons"]
        for fired in (reason, *also):
            guards[fired] = guards.get(fired, 0) + 1
        if entry.get("provisional"):
            matches.provisional_excess += 1
        if reason == "aggregate_cap":
            matches.aggregate_excess += 1
            if key is not None:
                aggregate_excess_keys.setdefault(
                    entry["id"], []
                ).append(key)
        elif reason == "deviation":
            matches.deviation_excess += 1
        elif reason == "aggregate_deviation_cap":
            matches.aggregate_deviation_excess += 1
        return False

    def matches(
        column, rule, value, group=None, group_by=None,
        rule_fingerprint=None, deviation=None, row=None,
        expected=None,
    ):
        candidates = list(groups.get((column, rule), ()))
        if group is not None:
            candidates += group_entries.get((group_by, rule, group), ())
        for entry in candidates:
            if (
                entry["rule_fingerprint"] is not None
                and entry["rule_fingerprint"] != rule_fingerprint
            ):
                continue
            if entry["value"] is not None and entry["value"] != value:
                continue
            entry["matched"] += 1
            if entry["legacy"]:
                delivered_now = _decimal_or_none(deviation)
                key_group = group
                current = entry["backfill_deviations"].get(
                    key_group
                )
                if current is None or (
                    delivered_now is not None
                    and (
                        current is None
                        or abs(delivered_now) > abs(current)
                    )
                ):
                    entry["backfill_deviations"][key_group] = (
                        delivered_now
                        if delivered_now is not None
                        else Decimal(0)
                    )
            ceiling = entry["ceiling"]
            ceiling_fired = (
                ceiling is not None
                and entry["matched"] > ceiling
            )
            deviation_fired = False
            bound = _decimal_or_none(entry["deviation_bound"])
            observed = _decimal_or_none(
                entry["observed_deviation"]
            )
            per_group = entry["deviation_bounds_by_group"]
            if per_group and group is not None:
                if group in per_group:
                    observed, bound = per_group[group]
                else:
                    # Never observed when acknowledged: the
                    # floor bound only, either direction.
                    observed, bound = Decimal(0), ACK_DEVIATION_FLOOR
            materiality = _decimal_or_none(
                entry["materiality_percent"]
            )
            expected_total = _decimal_or_none(expected)
            if (
                bound is not None
                and materiality is not None
                and expected_total is not None
            ):
                with localcontext() as context:
                    context.prec = 60
                    material = (
                        abs(expected_total) * materiality / 100
                    )
                bound = max(bound, material)
            if bound is not None:
                delivered = _decimal_or_none(deviation)
                sign_flip = (
                    delivered is not None
                    and observed not in (None, Decimal(0))
                    and delivered != 0
                    and (delivered < 0) != (observed < 0)
                )
                # A non-numeric failure (missing group, blank
                # total) under an acknowledgement that reviewed
                # no amount is the same failure mode the owner
                # accepted; under one that reviewed an amount it
                # is a mode change and counts again.
                same_non_numeric = (
                    delivered is None
                    and observed == Decimal(0)
                )
                if not same_non_numeric and (
                    delivered is None
                    or abs(delivered) > bound
                    or sign_flip
                ):
                    deviation_fired = True
            aggregate_full = (
                aggregate_cap is not None
                and matches.acknowledged_total >= aggregate_cap
            )
            if ceiling_fired or deviation_fired:
                also = []
                if ceiling_fired and deviation_fired:
                    also.append("deviation")
                if aggregate_full:
                    also.append("aggregate_cap")
                return _excess(
                    entry,
                    "ceiling" if ceiling_fired else "deviation",
                    also=also,
                )
            key = (column, rule, group, group_by, row)
            delivered_abs = _decimal_or_none(deviation)
            if delivered_abs is not None:
                deviation_by_key.setdefault(key, []).append(
                    (entry["id"], abs(delivered_abs))
                )
            if aggregate_full:
                return _excess(entry, "aggregate_cap", key)
            matches.acknowledged_total += 1
            if (
                aggregate_cap is not None
                or aggregate_deviation_cap is not None
            ):
                credited_keys.setdefault(entry["id"], []).append(
                    key
                )
            return True
        return False

    def finalize():
        """Reassign aggregate-cap credit fairly, then enforce
        the aggregate deviation cap; return (demoted_keys,
        promoted_keys) for the engine counts. Idempotent: a
        second call moves nothing."""
        if matches._finalized:
            return [], []
        if aggregate_cap is None and (
            aggregate_deviation_cap is None
        ):
            return [], []
        matches._finalized = True
        demoted = []
        promoted = []
        promoted_counts = {}

        def tally(ack_id, reason, delta):
            entry = ack_info[ack_id]
            reasons = entry["excess_reasons"]
            reasons[reason] = reasons.get(reason, 0) + delta
            if not reasons[reason]:
                del reasons[reason]
            guards = entry["guard_reasons"]
            guards[reason] = guards.get(reason, 0) + delta
            if not guards[reason]:
                del guards[reason]
            matches.excess += delta
            if reason == "aggregate_cap":
                matches.aggregate_excess += delta
            elif reason == "aggregate_deviation_cap":
                matches.aggregate_deviation_excess += delta
            if entry.get("provisional"):
                matches.provisional_excess += delta
            matches.excess_by_ack[ack_id] = (
                matches.excess_by_ack.get(ack_id, 0) + delta
            )
            if not matches.excess_by_ack[ack_id]:
                del matches.excess_by_ack[ack_id]

        if aggregate_cap is not None:
            candidates = {}
            for ack_id in ack_info:
                credited = len(credited_keys.get(ack_id, ()))
                excess = len(
                    aggregate_excess_keys.get(ack_id, ())
                )
                if credited or excess:
                    candidates[ack_id] = credited + excess
            if sum(candidates.values()) > aggregate_cap:
                reserves = {}
                for ack_id, total in candidates.items():
                    observed = ack_info[ack_id]["observed_count"]
                    reserves[ack_id] = (
                        total if observed is None
                        else min(total, observed)
                    )

                def split(amount, weights):
                    total_weight = sum(weights.values())
                    if amount <= 0 or total_weight <= 0:
                        return {ack_id: 0 for ack_id in weights}
                    shares = {}
                    remainders = []
                    for ack_id, weight in weights.items():
                        exact = amount * weight
                        shares[ack_id] = exact // total_weight
                        remainders.append(
                            (exact % total_weight, ack_id)
                        )
                    leftover = amount - sum(shares.values())
                    for _remainder, ack_id in sorted(
                        remainders, reverse=True
                    )[:leftover]:
                        shares[ack_id] += 1
                    return shares

                if sum(reserves.values()) <= aggregate_cap:
                    growth = {
                        ack_id: (
                            candidates[ack_id]
                            - reserves[ack_id]
                        )
                        for ack_id in candidates
                    }
                    extra = split(
                        aggregate_cap
                        - sum(reserves.values()),
                        growth,
                    )
                    quotas = {
                        ack_id: (
                            reserves[ack_id] + extra[ack_id]
                        )
                        for ack_id in candidates
                    }
                else:
                    quotas = split(aggregate_cap, reserves)
                for ack_id, quota in quotas.items():
                    credited = credited_keys.get(ack_id, [])
                    excess_keys = aggregate_excess_keys.get(
                        ack_id, []
                    )
                    if len(credited) > quota:
                        move = credited[quota:]
                        demoted.extend(move)
                        tally(
                            ack_id, "aggregate_cap", len(move)
                        )
                    elif quota > len(credited):
                        move = excess_keys[
                            : quota - len(credited)
                        ]
                        promoted.extend(move)
                        promoted_counts[ack_id] = len(move)
                        tally(
                            ack_id, "aggregate_cap", -len(move)
                        )

        if aggregate_deviation_cap is not None:
            # Credited numeric warnings after the count-cap
            # pass, with the deviation each carries. Demote
            # the largest absolute deviations first until the
            # total fits, so the biggest accepted deviation
            # resurfaces before smaller ones and attribution
            # never depends on validation order.
            demoted_counts = {}
            for key in demoted:
                demoted_counts[key] = (
                    demoted_counts.get(key, 0) + 1
                )
            remaining_deviations = {
                key: list(entries)
                for key, entries in deviation_by_key.items()
            }

            def take_deviation(key, ack_id=None):
                entries = remaining_deviations.get(key, [])
                for index, (owner, amount) in enumerate(
                    entries
                ):
                    if ack_id is None or owner == ack_id:
                        del entries[index]
                        return owner, amount
                return None

            credited_deviations = []
            for ack_id, keys in credited_keys.items():
                for key in keys:
                    if demoted_counts.get(key):
                        demoted_counts[key] -= 1
                        take_deviation(key, ack_id)
                        continue
                    taken = take_deviation(key, ack_id)
                    if taken is not None:
                        credited_deviations.append(
                            (key, ack_id, taken[1])
                        )
            for key in promoted:
                taken = take_deviation(key)
                if taken is not None:
                    credited_deviations.append(
                        (key, taken[0], taken[1])
                    )
            total = sum(
                (amount for _k, _a, amount
                 in credited_deviations),
                Decimal(0),
            )
            if total > aggregate_deviation_cap:
                credited_deviations.sort(
                    key=lambda item: (
                        -item[2], str(item[0]), item[1]
                    )
                )
                for key, ack_id, amount in credited_deviations:
                    if total <= aggregate_deviation_cap:
                        break
                    total -= amount
                    if key in promoted:
                        # Promoted by the count cap, demoted
                        # by deviation: net no engine move,
                        # one excess warning under the
                        # deviation reason. The aggregate cap
                        # also fired on it while streaming, so
                        # disclose both guards.
                        promoted.remove(key)
                        guards = ack_info[ack_id][
                            "guard_reasons"
                        ]
                        guards["aggregate_cap"] = (
                            guards.get("aggregate_cap", 0) + 1
                        )
                    else:
                        demoted.append(key)
                    tally(
                        ack_id,
                        "aggregate_deviation_cap",
                        1,
                    )
            # Refill: deviation demotion frees count-cap
            # headroom, so the next aggregate-excess warnings
            # take the freed credit instead of the cap going
            # unused. Priority rotates to the least recently
            # refill-credited rule identity: acknowledgements
            # sharing a column and rule kind share one queue
            # slot, so splitting one acknowledgement into
            # several cannot multiply its turns. A slot's
            # queue time is the latest credit-or-creation time
            # among its members, so a fresh split joins the
            # back of the queue instead of jumping ahead, and
            # crediting any member credits the slot (the
            # stamp lands on every member). Acknowledgement
            # id breaks ties, then validation order within
            # one acknowledgement. A candidate whose
            # deviation would break the deviation cap is
            # skipped and that guard is disclosed for it.
            if aggregate_cap is not None:
                credited_final = (
                    matches.acknowledged_total
                    - len(demoted) + len(promoted)
                )
                headroom = aggregate_cap - credited_final
                if headroom > 0:
                    # Sleeper floor: a never-credited
                    # acknowledgement queues by creation time,
                    # but not ahead of the current credit
                    # cycle, so an old sleeper cannot jump
                    # past everyone credited since it was made.
                    credited_stamps = [
                        info["refill_credited_at"]
                        for info in ack_info.values()
                        if info.get("refill_credited_at")
                    ]
                    sleeper_floor = (
                        min(credited_stamps)
                        if credited_stamps else ""
                    )
                    slot_times = {}
                    for info in ack_info.values():
                        slot = (info["column"], info["rule"])
                        stamp = (
                            info.get("refill_credited_at")
                            or max(
                                info.get("ack_created_at") or "",
                                sleeper_floor,
                            )
                        )
                        if stamp > slot_times.get(slot, ""):
                            slot_times[slot] = stamp
                    # Persisted slot clock: monotonic across
                    # member removal and reactivation.
                    for slot, stamp in (
                        slot_queue_times or {}
                    ).items():
                        if stamp > slot_times.get(slot, ""):
                            slot_times[slot] = stamp

                    slot_credited = {}
                    for info in ack_info.values():
                        slot = (info["column"], info["rule"])
                        if info.get("refill_credited_at"):
                            slot_credited[slot] = True
                    for slot in (slot_queue_times or {}):
                        slot_credited[slot] = True

                    def refill_priority(ack_id):
                        info = ack_info[ack_id]
                        slot = (info["column"], info["rule"])
                        return (
                            slot_times.get(slot, ""),
                            # At equal queue time a slot that
                            # has never taken credit goes
                            # before one credited at that
                            # moment: the sleeper floor caps
                            # aging at the cycle start, it
                            # does not erase the wait.
                            1 if slot_credited.get(slot) else 0,
                            ack_id,
                        )

                    for ack_id in sorted(
                        aggregate_excess_keys,
                        key=refill_priority,
                    ):
                        if headroom <= 0:
                            break
                        excess_keys = aggregate_excess_keys[
                            ack_id
                        ]
                        start = promoted_counts.get(ack_id, 0)
                        for key in excess_keys[start:]:
                            if headroom <= 0:
                                break
                            amount = Decimal(0)
                            for owner, value in (
                                remaining_deviations.get(
                                    key, []
                                )
                            ):
                                if owner == ack_id:
                                    amount = value
                                    break
                            if (
                                total + amount
                                > aggregate_deviation_cap
                            ):
                                guards = ack_info[ack_id][
                                    "guard_reasons"
                                ]
                                guards[
                                    "aggregate_deviation_cap"
                                ] = guards.get(
                                    "aggregate_deviation_cap",
                                    0,
                                ) + 1
                                continue
                            total += amount
                            promoted.append(key)
                            if ack_id not in (
                                matches.refill_credited
                            ):
                                matches.refill_credited.append(
                                    ack_id
                                )
                            tally(
                                ack_id, "aggregate_cap", -1
                            )
                            headroom -= 1
        return demoted, promoted

    matches.finalize = finalize
    matches.refill_credited = []
    matches._finalized = False
    matches.excess = 0
    matches.excess_by_ack = {}
    matches.aggregate_excess = 0
    matches.deviation_excess = 0
    matches.aggregate_deviation_excess = 0
    matches.provisional_excess = 0
    matches.aggregate_cap = aggregate_cap
    matches.aggregate_deviation_cap = (
        _decimal_text(aggregate_deviation_cap)
        if aggregate_deviation_cap is not None else None
    )
    matches.acknowledged_total = 0
    matches.ack_info = ack_info
    return matches
