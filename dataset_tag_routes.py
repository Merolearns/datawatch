"""Dataset tag add and remove routes (track UN).

Extracted verbatim from dataset_detail_routes.py: the two
tag POST views for the dataset detail page. A pre-existing
pin holds the registered views' module home on
dataset_detail_routes, so that module keeps thin wrappers
under the original names, signatures, and docstrings; the
wrappers delegate here through the dataset_tag_routes
module object, and builder_routes still binds and registers
the dataset_detail_routes names, so URLs, methods, bare
endpoint names, registration order, and the total route
count are unchanged.

Every collaborator (the flask names, store, and
_render_dataset) is resolved through the
dataset_detail_routes module object at call time, so
patching any of those names on dataset_detail_routes
governs these bodies exactly as it governed the inline
originals. Patch dataset_tag_routes for the bodies
themselves; patching dataset_detail_routes.dataset_tags_add
or dataset_detail_routes.dataset_tags_remove replaces only
the wrapper binding. The leaf bodies pickle under the
dataset_tag_routes path, which did not exist before. The
pickle reference (module plus qualname) for the resident
names is unchanged; the object it resolves to is the new
delegating wrapper, not the original body. No application
module uses pickle at runtime.

Because the wrappers delegate through this module object
at call time, patching dataset_tag_routes.dataset_tags_add
reaches views already registered with Flask; patching the
dataset_detail_routes name does not, since builder_routes
bound the wrapper object at registration, the same reason
patching the resident name never reached the registered
view before the move.

Tracebacks differ from the inline originals in one
sanctioned way: an exception raised inside a body shows
the wrapper frame in dataset_detail_routes above the body
frame in this module, and the resident names are new
function objects whose code objects and source are the
wrappers'.

The bottom import binds the resident module object once,
at leaf import time. That assumes no tag view is called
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


def dataset_tags_add(dataset_id):
    dataset = _routes.store.get_dataset(
        _routes.current_app.config["DB_PATH"], dataset_id
    )
    if dataset is None or dataset["user_id"] != _routes.session["user_id"]:
        _routes.abort(404)
    raw = _routes.request.form.get("tags", "")
    _tags, error = _routes.store.add_dataset_tags(
        _routes.current_app.config["DB_PATH"],
        dataset_id,
        _routes.session["user_id"],
        raw.split(","),
    )
    if error:
        return _routes._render_dataset(dataset, error), 400
    return _routes.redirect(
        _routes.url_for("dataset_detail", dataset_id=dataset_id) + "#tags"
    )


def dataset_tags_remove(dataset_id):
    dataset = _routes.store.get_dataset(
        _routes.current_app.config["DB_PATH"], dataset_id
    )
    if dataset is None or dataset["user_id"] != _routes.session["user_id"]:
        _routes.abort(404)
    _routes.store.remove_dataset_tag(
        _routes.current_app.config["DB_PATH"],
        dataset_id,
        _routes.session["user_id"],
        _routes.request.form.get("tag", ""),
    )
    return _routes.redirect(
        _routes.url_for("dataset_detail", dataset_id=dataset_id) + "#tags"
    )


# Bottom import, do not move: the leaf resolves every
# collaborator through the resident module object at call
# time. dataset_detail_routes imports this module near its
# top, so the resident module object is bound here while it
# is still initializing; attribute lookups happen later, at
# call time, when it is fully loaded.
import dataset_detail_routes as _routes
