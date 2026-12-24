"""Group rename transition span validation (track QD).

Extracted verbatim from group_rename_review; group_rename_review
re-exports the constants and the validator so existing callers
are unchanged. Patch target for MAX_RENAME_TRANSITION_DELIVERIES,
MAX_RENAME_TRANSITION_DAYS, and validate_transition_span is
group_rename_transition_span. Imports the standard library only;
never imports group_rename_review, group_rename, or store.
"""


MAX_RENAME_TRANSITION_DELIVERIES = 100
MAX_RENAME_TRANSITION_DAYS = 365


def validate_transition_span(transition_deliveries, transition_days):
    """Return an error string for an invalid transition span.

    At most one span may be given, and each span must be a plain
    int (never a bool) inside its cap. Returns None when the span
    is acceptable, including when neither span is given.
    """
    if transition_deliveries is not None and transition_days is not None:
        return (
            "Pick one transition span: a number of deliveries or "
            "a number of days, not both."
        )
    if transition_deliveries is not None and not (
        isinstance(transition_deliveries, int)
        and not isinstance(transition_deliveries, bool)
        and 1 <= transition_deliveries
        <= MAX_RENAME_TRANSITION_DELIVERIES
    ):
        return (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DELIVERIES} deliveries."
        )
    if transition_days is not None and not (
        isinstance(transition_days, int)
        and not isinstance(transition_days, bool)
        and 1 <= transition_days <= MAX_RENAME_TRANSITION_DAYS
    ):
        return (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DAYS} days."
        )
    return None
