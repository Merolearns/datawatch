"""Dataset schedule, alert-rules, and allowed-value routes (track UR).

Extracted verbatim from dataset_detail_routes.py: the three
action POST views for the dataset detail page (the schedule
form, the alert-rules form, and the add-allowed-value form).
A pre-existing pin holds the registered views' module home
on dataset_detail_routes, so that module keeps thin
wrappers under the original names and signatures; the
wrappers delegate here through the dataset_action_routes
module object, and builder_routes still binds and registers
the dataset_detail_routes names, so URLs, methods, bare
endpoint names, registration order, and the total route
count are unchanged.

Every collaborator (the flask names, store, VALID_INTERVALS,
and _render_dataset) is resolved through the
dataset_detail_routes module object at call time, so
patching any of those names on dataset_detail_routes
governs these bodies exactly as it governed the inline
originals. Patch only the view functions on
dataset_action_routes for the bodies themselves; patch
collaborators only on dataset_detail_routes. The leaf binds
no collaborators of its own, so setting a collaborator name
on dataset_action_routes is a no-op (pinned). Patching
dataset_detail_routes.dataset_schedule,
dataset_detail_routes.dataset_alert_rules, or
dataset_detail_routes.dataset_add_allowed_value replaces
only the wrapper binding. An audit of the moved bodies
confirms every collaborator occurrence in them is a load,
never a binding target (no assignment, walrus, loop, except,
or with target, no import, no del, no global statement),
and none of the moved definitions carries a decorator,
a default value, or an annotation, so nothing in the moved
code evaluates a collaborator at leaf import time. The leaf bodies pickle under the
dataset_action_routes path, which did not exist before. The
pickle reference (module plus qualname) for the resident
names is unchanged; the object it resolves to is the new
delegating wrapper, not the original body. No application
module uses pickle at runtime.

Because the wrappers delegate through this module object
at call time, patching dataset_action_routes.dataset_schedule
(and its siblings) reaches views already registered with
Flask; patching the dataset_detail_routes name does not,
since builder_routes bound the wrapper object at
registration, the same reason patching the resident name
never reached the registered view before the move.

Tracebacks differ from the inline originals in one
sanctioned way: an exception raised inside a body shows
the wrapper frame in dataset_detail_routes above the body
frame in this module, and the resident names are new
function objects whose code objects and source are the
wrappers'.

The bottom import binds the resident module object once,
at leaf import time. That assumes no action view is called
before both modules finish initializing (imports complete
before the app serves requests) and that a failed first
import of dataset_detail_routes is not retried in the same
process: after such a failure Python drops the resident
from sys.modules while this leaf stays cached holding the
orphaned object, and a retried import would create a
second resident module this leaf does not see. No
application or test path retries a failed import
in-process.
"""


def dataset_schedule(dataset_id):
    dataset = _routes.store.get_dataset(
        _routes.current_app.config["DB_PATH"], dataset_id
    )
    if dataset is None or dataset["user_id"] != _routes.session["user_id"]:
        _routes.abort(404)
    try:
        interval = int(_routes.request.form.get("interval_minutes", "").strip())
    except ValueError:
        interval = None
    if interval not in _routes.VALID_INTERVALS:
        return _routes._render_dataset(dataset, "Pick a valid interval.")
    enabled = _routes.request.form.get("enabled") == "on"
    _routes.store.upsert_schedule(
        _routes.current_app.config["DB_PATH"], dataset_id, interval, enabled
    )
    return _routes.redirect(
        _routes.url_for("dataset_detail", dataset_id=dataset_id)
    )


def dataset_alert_rules(dataset_id):
    dataset = _routes.store.get_dataset(
        _routes.current_app.config["DB_PATH"], dataset_id
    )
    if dataset is None or dataset["user_id"] != _routes.session["user_id"]:
        _routes.abort(404)
    score_raw = (_routes.request.form.get("score_below") or "").strip()
    errors_raw = (_routes.request.form.get("errors_above") or "").strip()
    warnings_raw = (_routes.request.form.get("warnings_above") or "").strip()

    score_below = None
    if score_raw:
        try:
            score_below = float(score_raw)
        except ValueError:
            score_below = None
            return _routes._render_dataset(
                dataset, "Score threshold must be a number between 0 and 100."
            )
        if not 0 <= score_below <= 100:
            return _routes._render_dataset(
                dataset, "Score threshold must be a number between 0 and 100."
            )

    errors_above = None
    if errors_raw:
        try:
            errors_above = int(errors_raw)
        except ValueError:
            return _routes._render_dataset(
                dataset,
                "Error threshold must be a whole number of 0 or more.",
            )
        if errors_above < 0:
            return _routes._render_dataset(
                dataset,
                "Error threshold must be a whole number of 0 or more.",
            )

    warnings_above = None
    if warnings_raw:
        try:
            warnings_above = int(warnings_raw)
        except ValueError:
            return _routes._render_dataset(
                dataset,
                "Warning threshold must be a whole number of 0 or more.",
            )
        if warnings_above < 0:
            return _routes._render_dataset(
                dataset,
                "Warning threshold must be a whole number of 0 or more.",
            )

    _routes.store.set_alert_rules(
        _routes.current_app.config["DB_PATH"],
        dataset_id,
        score_below,
        errors_above,
        warnings_above,
    )
    return _routes.redirect(
        _routes.url_for("dataset_detail", dataset_id=dataset_id)
    )


def dataset_add_allowed_value(dataset_id):
    dataset = _routes.store.get_dataset(
        _routes.current_app.config["DB_PATH"], dataset_id
    )
    if dataset is None or dataset["user_id"] != _routes.session["user_id"]:
        _routes.abort(404)
    try:
        run_id = int(_routes.request.form.get("run_id", ""))
    except ValueError:
        run_id = None
    _version, error = _routes.store.add_allowed_value(
        _routes.current_app.config["DB_PATH"],
        dataset_id,
        _routes.session["user_id"],
        _routes.request.form.get("column", ""),
        _routes.request.form.get("value", ""),
        run_id=run_id,
    )
    if error:
        return _routes._render_dataset(dataset, error), 400
    return _routes.redirect(
        _routes.url_for("dataset_detail", dataset_id=dataset_id)
        + "#warning-values"
    )


# Bottom import, do not move: the leaf resolves every
# collaborator through the resident module object at call
# time. dataset_detail_routes imports this module near its
# top, so the resident module object is bound here while it
# is still initializing; attribute lookups happen later, at
# call time, when it is fully loaded.
import dataset_detail_routes as _routes
