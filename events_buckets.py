"""Measurement value bucketing helpers (track VG).

Extracted verbatim from events_schema: the generic bucket walk and the
seven named wrappers that group counts of rows, violations, scores,
deliveries, columns, amounts, and days into their fixed label ranges.
events_schema re-exports every name here so existing callers are
unchanged, and identity holds at every hop (this module's function is
the events_schema attribute is the events attribute).

The wrappers read the BUCKETS and ENUMS tables through the
events_schema module object at call time, resolved by the import at
the bottom of this module, so patching events_schema.BUCKETS or
events_schema.ENUMS governs these bodies exactly as it did when they
were inline. Patch this module for the bucket bodies themselves.
Patching a bucket name on events_schema replaces only that re-export
binding, and rebinding a name here does not rebind events_schema.

The moved functions pickle under this module's path; old-path pickles
naming events_schema resolve through its re-export bindings. No
application module uses pickle at runtime. No client data belongs in
this module: the wrappers only ever see counts and amounts, never
file names, cell values, or emails.
"""


def bucket(value, bounds, labels):
    for bound, label in zip(bounds, labels):
        if value <= bound:
            return label
    return labels[-1]


def rows_bucket(n):
    return bucket(
        n, [0, 1, 10, 100, 1000, 10000], _events_schema_module.BUCKETS["row_bucket"]
    )


def violations_bucket(n):
    return bucket(
        n, [0, 1, 10, 100, 1000], _events_schema_module.BUCKETS["violation_bucket"]
    )


def score_bucket(n):
    for edge, label in zip((50, 80, 90, 95, 100), _events_schema_module.BUCKETS["score_bucket"]):
        if n < edge:
            return label
    return "100"


def delivery_bucket(n):
    return bucket(
        n, [0, 1, 2, 3, 5, 10], _events_schema_module.BUCKETS["delivery_index_bucket"]
    )


def columns_bucket(n):
    return bucket(
        n,
        [1, 5, 10, 25, 50],
        _events_schema_module.ENUMS["column_count_bucket"],
    )


def amount_bucket(cents):
    return bucket(
        cents, [0, 999, 4999, 9999, 24999], _events_schema_module.BUCKETS["amount_bucket"]
    )


def days_bucket(n):
    return bucket(
        n, [0, 1, 7, 30, 90], _events_schema_module.BUCKETS["days_from_first_bucket"]
    )


# Bottom import, do not move above the function definitions:
# events_schema imports this module for its re-exports, and the
# wrappers resolve its tables through the module object at call time.
import events_schema as _events_schema_module  # noqa: E402
