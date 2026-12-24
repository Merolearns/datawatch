"""Stored-run violation metadata rebuild.

Track OZ split: the violation_metadata body lives here, moved out
of violation_counts. The ViolationCounts class stays resident in
violation_counts, so this leaf takes it as an injected factory
argument and never imports violation_counts or engine.
violation_counts.violation_metadata remains the public entry point:
it is a thin wrapper that passes violation_counts' current
ViolationCounts at call time, so violation_counts stays the
canonical patch point for counting behavior. Patching
violation_counts.ViolationCounts or violation_counts.MAX_VIOLATIONS
governs this rebuild exactly as before the split, and the known
split-brain asymmetry is unchanged: patching engine.MAX_VIOLATIONS
affects only the truncation reads in dataset_crud and run_read,
while counting internals read violation_counts.MAX_VIOLATIONS.
Patch this leaf's violation_metadata function here for the rebuild
logic itself; rebinding it on violation_counts or engine does not
affect the wrapper, which resolves it through this module object.
The only names this leaf resolves outside itself are the injected
factory and guard_metadata.guard_reason_totals, held here as the
identical object. This leaf deliberately defines no ViolationCounts
and no MAX_VIOLATIONS: patching those names here would silently do
nothing, so they are absent rather than misleading. Only the
violation_counts wrapper is a persistent or cross-process
reference; this leaf function is never stored, queued, or
registered by path, because pickles naming it would not unpickle
on a rollback build from before this split.
"""

from guard_metadata import guard_reason_totals


def violation_metadata(result, counts_factory):
    """Read exact metadata, with a fallback for pre-migration runs."""
    counts = counts_factory()
    for violation in result.get("violations", []):
        counts.append(dict(violation))
    metadata = counts.result()
    metadata.pop("violations")
    metadata["cross_skipped"] = result.get("cross_skipped", 0)
    metadata["cross_filtered"] = result.get("cross_filtered", 0)
    metadata["acknowledgement_excess_warnings"] = result.get(
        "acknowledgement_excess_warnings", 0
    )
    metadata["acknowledgement_excess_detail"] = result.get(
        "acknowledgement_excess_detail", []
    )
    precedence, guards = guard_reason_totals(
        metadata["acknowledgement_excess_detail"]
    )
    metadata["acknowledgement_excess_reasons"] = result.get(
        "acknowledgement_excess_reasons", precedence
    )
    metadata["acknowledgement_guard_reasons"] = result.get(
        "acknowledgement_guard_reasons", guards
    )
    metadata["acknowledgement_refill_credited"] = result.get(
        "acknowledgement_refill_credited", 0
    )
    metadata["acknowledgement_aggregate_excess_warnings"] = (
        result.get("acknowledgement_aggregate_excess_warnings", 0)
    )
    metadata["acknowledgement_deviation_excess_warnings"] = (
        result.get("acknowledgement_deviation_excess_warnings", 0)
    )
    metadata["acknowledgement_aggregate_cap"] = result.get(
        "acknowledgement_aggregate_cap"
    )
    metadata[
        "acknowledgement_aggregate_deviation_excess_warnings"
    ] = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    metadata["acknowledgement_aggregate_deviation_cap"] = (
        result.get("acknowledgement_aggregate_deviation_cap")
    )
    metadata["acknowledgement_provisional_excess_warnings"] = (
        result.get(
            "acknowledgement_provisional_excess_warnings", 0
        )
    )
    if "violations_total" in result:
        metadata["violations_total"] = result["violations_total"]
        metadata["violations_truncated"] = result.get(
            "violations_truncated",
            result["violations_total"] > len(result.get("violations", [])),
        )
        metadata["violations_summary"] = result.get(
            "violations_summary", metadata["violations_summary"]
        )
        metadata["bad_rows"] = result.get("bad_rows", metadata["bad_rows"])
        metadata["warning_rows"] = result.get(
            "warning_rows", metadata["warning_rows"]
        )
        metadata["acknowledged_warning_rows"] = result.get(
            "acknowledged_warning_rows",
            metadata["acknowledged_warning_rows"],
        )
    else:
        metadata["violations_truncated"] = False
    return metadata
