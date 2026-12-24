"""Public example gallery routes (track PJ).

Extracted from checker_routes.py: the examples index, the example
page, and the sample CSV download. checker_routes registers the
routes on its blueprint in their original position and re-exports
every name here, so existing callers are unchanged.
checker_example_routes is canonical for patching these views;
rebinding them on checker_routes does not affect leaf-internal
calls. Importing this module alone registers nothing;
checker_routes is the registration entry point. The EXAMPLES dict
is the same object checker exposes (both come from examples), the
form page helper is checker_save_routes' own, and public_base is
public_pages' own, so this module never imports checker or
checker_routes and either module can be imported first.
"""

from flask import Response, abort, render_template

from checker_save_routes import _form_page
from examples import EXAMPLES
from public_pages import public_base


def examples_index():
    return render_template(
        "examples.html",
        examples=EXAMPLES,
        canonical_url=public_base() + "/examples",
    )


def example_page(slug):
    if slug not in EXAMPLES:
        abort(404)
    return _form_page("example.html", slug)


def example_sample(slug):
    ex = EXAMPLES.get(slug)
    if ex is None:
        abort(404)
    return Response(
        ex["sample"],
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{slug}-sample.csv"'
        },
    )


def register(bp):
    bp.add_url_rule("/examples", view_func=examples_index)
    bp.add_url_rule("/examples/<slug>", view_func=example_page)
    bp.add_url_rule("/examples/<slug>/sample.csv", view_func=example_sample)
