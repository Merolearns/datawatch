"""Group rename pairing (track HC).

Extracted verbatim from cross_aggregate.py: folded-name
comparison, edit distance, and the conservative pairing of
missing expected groups with unexpected arrivals.
cross_aggregate re-exports every name here so existing callers
are unchanged. This leaf never imports cross_aggregate,
cross_rules, or engine; patch names here, not on
cross_aggregate, for internal calls.
"""

import re

from cross_core import MAX_ALLOWED_VALUE


def _normalize_group_name(value):
    """Name folded for rename comparison: case, spacing, and
    punctuation differences disappear, so "North-West", "north west",
    and "NORTH  WEST" all read as the same group typed differently."""
    folded = re.sub(r"[^0-9a-z]+", " ", value.casefold())
    return " ".join(folded.split())


def _edit_distance(left, right):
    """Optimal string alignment distance: insert, delete, substitute,
    or transpose adjacent characters, each costing one. A transposed
    pair ("Nroth" for "North") is one typo, not two."""
    rows = [list(range(len(right) + 1))]
    for i, lch in enumerate(left, 1):
        row = [i]
        for j, rch in enumerate(right, 1):
            cost = 0 if lch == rch else 1
            best = min(
                rows[i - 1][j] + 1,
                row[j - 1] + 1,
                rows[i - 1][j - 1] + cost,
            )
            if (
                i > 1 and j > 1
                and lch == right[j - 2] and left[i - 2] == rch
            ):
                best = min(best, rows[i - 2][j - 2] + 1)
            row.append(best)
        rows.append(row)
    return rows[-1][-1]


def group_names_look_alike(expected, arrived):
    """True when an arrived group reads as a mistyped expected one.

    Equal after folding case, spacing, and punctuation, or within a
    small edit distance: one edit for names up to six characters,
    two for longer names, and never half the name or more, so short
    distinct codes (A1 against A2 is one edit on two characters,
    half the name) do not pair.
    """
    if expected == arrived:
        return False
    folded_expected = _normalize_group_name(expected)
    folded_arrived = _normalize_group_name(arrived)
    if not folded_expected or not folded_arrived:
        return False
    if folded_expected == folded_arrived:
        return True
    # Names differing only in their numbers are distinct groups
    # (Store 1001 against Store 1002, FY2024 against FY2025), not
    # typos of each other.
    if re.sub(r"\d+", "#", folded_expected) == re.sub(
        r"\d+", "#", folded_arrived
    ):
        return False
    shortest = min(len(folded_expected), len(folded_arrived))
    if shortest < 4:
        return False
    limit = 1 if shortest <= 10 else 2
    if abs(len(folded_expected) - len(folded_arrived)) > limit:
        return False
    distance = _edit_distance(folded_expected, folded_arrived)
    return distance <= limit and distance * 2 < shortest


def pair_group_renames(missing, unexpected):
    """Pair missing expected groups with look-alike arrived groups.

    Returns {missing: arrived}. Each arrived group pairs with at
    most one missing group, closest match first (folded-equal beats
    edited, then smaller distance), so two missing names never both
    claim the same arrival. Pairing is a suggestion for the owner;
    nothing is accepted silently.
    """
    # Bound the pairing work: arrived names longer than any legal
    # expected value can never be accepted as a rename, and the
    # candidate set is capped deterministically.
    unexpected = sorted(
        name for name in unexpected
        if len(name) <= MAX_ALLOWED_VALUE
    )[:2000]
    candidates = []
    for expected in missing:
        for arrived in unexpected:
            if not group_names_look_alike(expected, arrived):
                continue
            folded = (
                _normalize_group_name(expected)
                == _normalize_group_name(arrived)
            )
            distance = _edit_distance(
                _normalize_group_name(expected),
                _normalize_group_name(arrived),
            )
            candidates.append(
                (0 if folded else 1, distance, expected, arrived)
            )
    # An ambiguous tie (two arrivals equally close to one missing
    # group) pairs nothing: guessing wrong renames the wrong group.
    best = {}
    for folded, distance, expected, _arrived in candidates:
        score = (folded, distance)
        if expected not in best or score < best[expected][0]:
            best[expected] = (score, 1)
        elif score == best[expected][0]:
            best[expected] = (score, best[expected][1] + 1)
    candidates = [
        candidate for candidate in candidates
        if best[candidate[2]][1] == 1
    ]
    pairs = {}
    claimed = set()
    for _folded, _distance, expected, arrived in sorted(candidates):
        if expected in pairs or arrived in claimed:
            continue
        pairs[expected] = arrived
        claimed.add(arrived)
    return pairs
