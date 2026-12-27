"""Eligibility predicate for the weekly measurement report.

Extracted from events_report.py (track UU). This module is the
patch target for eligible: patch
events_report_eligible.eligible, not events_report.eligible,
for leaf-internal resolution; report in events_report passes
it to the headline section and calls it in the funnel pass
through its own re-export binding. The predicate is pure: an
event counts for a step when its type is one of the step's
types, a saved contract counts only when it is the account's
first contract, and a price answer counts only when the price
was actually stated. It was previously a nested function
inside report and not picklable by path; this function
pickles under the events_report_eligible path, and no
application module uses pickle at runtime.
"""


def eligible(e, types):
    return (
        e["event_type"] in types
        and (
            e["event_type"] != "contract_saved"
            or e["props"].get("is_first_contract")
        )
        and (
            e["event_type"] != "price_stated"
            or e["props"].get("response") == "stated"
        )
    )
