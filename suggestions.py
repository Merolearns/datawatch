"""Alert threshold suggestions from a dataset's own delivery history.

Owners otherwise guess score and error thresholds. When a dataset has
enough real deliveries, suggest thresholds from what normal looks like
for that file:

- Basis: the most recent WINDOW deliveries. A delivery is a manual,
  API, or URL-fetch run with rows; scheduled re-checks of the stored
  file never count, and the sample dataset gets no suggestion.
- Minimum: MIN_DELIVERIES deliveries. Below that the page says so
  plainly instead of guessing from almost no history.
- Score: the 10th percentile of delivery scores, minus a 1 point
  buffer, clamped to 0..100 and rounded to one decimal. Alert when a
  delivery scores worse than the worst decile of normal. A file that
  always scores 100 suggests 99; a file that normally scores 90 to
  100 suggests about 90.
- Errors: the 90th percentile of delivery error counts, rounded up.
  Alert when errors exceed what 90 percent of deliveries stayed at or
  under. A file that is normally clean suggests 0.
- Percentiles use linear interpolation between closest ranks (the
  common spreadsheet/numpy definition), not nearest-rank: at small
  delivery counts nearest-rank p10 is simply the single worst
  delivery, so one bad day would tune the threshold to catastrophe
  and the alert would never fire. Interpolation keeps one outlier
  from defining normal while still reacting to genuinely volatile
  history.

Suggestions only fill the alert-rules form for review. Nothing is
saved until the owner submits the form.
"""

import math

MIN_DELIVERIES = 5
WINDOW = 30
SCORE_BUFFER = 1.0


def _percentile(values, percent):
    """Linear-interpolation percentile (spreadsheet/numpy definition)."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = percent / 100 * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[int(position)])
    fraction = position - lower
    return ordered[lower] + fraction * (ordered[upper] - ordered[lower])


def threshold_suggestions(deliveries):
    """Suggestion dict from delivery rows, or a not-enough-history dict.

    deliveries is a list of mappings with score and errors, newest
    first, already limited to real deliveries by the caller. Only the
    most recent WINDOW are used.
    """
    recent = list(deliveries)[:WINDOW]
    if len(recent) < MIN_DELIVERIES:
        return {
            "enough": False,
            "deliveries": len(recent),
            "minimum": MIN_DELIVERIES,
        }
    scores = [float(row["score"]) for row in recent]
    errors = [int(row["errors"]) for row in recent]
    score_p10 = round(_percentile(scores, 10), 1)
    errors_p90 = round(_percentile(errors, 90), 1)
    score_below = max(0.0, min(100.0, round(score_p10 - SCORE_BUFFER, 1)))
    return {
        "enough": True,
        "deliveries": len(recent),
        "minimum": MIN_DELIVERIES,
        "score_below": score_below,
        "errors_above": math.ceil(errors_p90),
        "score_p10": score_p10,
        "errors_p90": errors_p90,
        "median_score": round(_percentile(scores, 50), 1),
    }
