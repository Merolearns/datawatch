"""Guard disclosure and truncation wording (track GV).

Extracted verbatim from engine.py; engine re-exports every name
here so existing callers are unchanged. Patch names in this
module, not in engine, when a test needs to substitute one.
"""

def truncation_notice(result):
    return f"Retained {len(result['violations']):,} of {result['violations_total']:,} violations."


GUARD_REASON_ORDER = (
    "ceiling",
    "deviation",
    "aggregate_cap",
    "aggregate_deviation_cap",
)


GUARD_REASON_LABELS = {
    "ceiling": "the ceiling",
    "deviation": "the deviation bound",
    "aggregate_cap": "the dataset aggregate cap",
    "aggregate_deviation_cap": (
        "the dataset aggregate deviation cap"
    ),
}


def guard_reason_totals(detail):
    """Aggregate (precedence, guard) reason counts across the
    per-acknowledgement excess detail. Precedence counts each
    excess warning once, under the first guard that fired;
    guard counts every guard that demonstrably fired, so one
    warning can appear under more than one guard and the guard
    counts do not add up to the excess total. Counts only:
    no acknowledged values or group names, so the totals are
    safe for alerts, share pages, and the digest."""
    precedence = {}
    guards = {}
    for item in detail or []:
        for reason, count in (item.get("reasons") or {}).items():
            if count:
                precedence[reason] = (
                    precedence.get(reason, 0) + count
                )
        for reason, count in (
            item.get("guard_reasons") or {}
        ).items():
            if count:
                guards[reason] = guards.get(reason, 0) + count
    ordered = [
        reason for reason in GUARD_REASON_ORDER
        if reason in precedence or reason in guards
    ] + sorted(
        (set(precedence) | set(guards))
        - set(GUARD_REASON_ORDER)
    )
    return (
        {reason: precedence[reason] for reason in ordered
         if reason in precedence},
        {reason: guards[reason] for reason in ordered
         if reason in guards},
    )


def guard_disclosure(detail):
    """One plain sentence naming every guard that fired on
    excess warnings, or None when the guard counts match the
    precedence counts already disclosed (nothing was hidden
    behind another guard). Non-additive wording is explicit
    because one warning can sit under several guards."""
    precedence, guards = guard_reason_totals(detail)
    if not guards or guards == precedence:
        return None
    parts = ", ".join(
        f"{count} past {GUARD_REASON_LABELS.get(reason, reason)}"
        for reason, count in guards.items()
    )
    total = sum(precedence.values())
    return (
        f"The {total} excess warning"
        f"{'s are' if total != 1 else ' is'} counted once "
        "each in the totals above. Counting every "
        "acknowledgement guard that fired, including ones "
        "hidden behind another (one warning can appear "
        "under more than one guard, so these counts do "
        f"not add up): {parts}."
    )


def _excess_detail(matcher):
    """Per-acknowledgement excess breakdown from a matcher, or []
    when the matcher carries no tallies."""
    excess_by_ack = getattr(matcher, "excess_by_ack", None)
    ack_info = getattr(matcher, "ack_info", None)
    if not excess_by_ack or not ack_info:
        return []
    detail = []
    for ack_id, excess in excess_by_ack.items():
        info = ack_info.get(ack_id, {})
        detail.append(
            {
                "acknowledgement_id": ack_id,
                "column": info.get("column"),
                "rule": info.get("rule"),
                "value": info.get("value"),
                "group": info.get("group"),
                "group_by": info.get("group_by"),
                "ceiling": info.get("ceiling"),
                "matched": info.get("matched"),
                "excess": excess,
                "reasons": info.get("excess_reasons", {}),
                "guard_reasons": info.get("guard_reasons", {}),
                "deviation_bound": info.get("deviation_bound"),
                "provisional": bool(info.get("provisional")),
            }
        )
    detail.sort(key=lambda item: -item["excess"])
    return detail
