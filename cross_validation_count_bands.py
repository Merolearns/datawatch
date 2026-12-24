"""Count-band cross-rule validation (track OK).

Extracted verbatim from cross_validation.py: the row count
band and group count band branches of _validate_cross_rules.
cross_validation imports both names back and calls them from
its dispatcher, so existing callers are unchanged. This leaf
never imports cross_validation, cross_rules or engine. The
dispatcher resolves the names through cross_validation, so
patch them there to change dispatcher behavior; patch them
here for direct leaf callers.
"""

import parser_caps


def _validate_row_count_band(rule):
    for key in ("min_rows", "max_rows"):
        value = rule.get(key)
        if value is None:
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= parser_caps.MAX_ROWS
        ):
            raise ValueError(
                f"Row count rule {key} must be a whole "
                f"number from 0 to {parser_caps.MAX_ROWS:,}."
            )
    if rule.get("min_rows") is None and rule.get("max_rows") is None:
        raise ValueError(
            "A row count rule needs a minimum, a maximum, "
            "or both."
        )
    if rule.get("min_rows") == 0 and rule.get("max_rows") is None:
        raise ValueError(
            "A row count minimum of 0 checks nothing; give a "
            "real minimum or a maximum."
        )
    if (
        rule.get("min_rows") is not None
        and rule.get("max_rows") is not None
        and rule["min_rows"] > rule["max_rows"]
    ):
        raise ValueError(
            "Row count rule minimum is above its maximum."
        )


def _validate_group_count_band(rule):
    for key in ("min_rows", "max_rows"):
        value = rule.get(key)
        if value is None:
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= parser_caps.MAX_ROWS
        ):
            raise ValueError(
                f"Group count rule {key} must be a whole "
                f"number from 0 to {parser_caps.MAX_ROWS:,}."
            )
    if rule.get("min_rows") is None and rule.get("max_rows") is None:
        raise ValueError(
            "A group count rule needs a minimum, a maximum, "
            "or both."
        )
    if rule.get("min_rows") == 0 and rule.get("max_rows") is None:
        raise ValueError(
            "A group count minimum of 0 checks nothing; "
            "give a real minimum or a maximum."
        )
    if (
        rule.get("min_rows") is not None
        and rule.get("max_rows") is not None
        and rule["min_rows"] > rule["max_rows"]
    ):
        raise ValueError(
            "Group count rule minimum is above its maximum."
        )
