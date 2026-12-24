"""Public checker routes (track GH).

Extracted from checker.py: the landing/check/template/example
routes, the anonymous-check gate, and the public info pages (api
docs, accessibility, changelog, robots, sitemap). The
save-as-contract group lives in checker_save_routes (track JT),
the admission gate lives in checker_gate (track LS), the example
gallery routes live in checker_example_routes (track PJ), and
the check view and upload handler live in checker_check_routes
(track QL).
checker.py keeps parsing, inference, and sanitizing and
re-exports every name here, so existing callers are unchanged.

The blueprint is defined here first, then checker core is imported;
route bodies read core helpers through the checker module at call
time, so patching checker.read_upload and friends keeps working.
checker_routes is canonical for patching the route helpers that
stay here; the check view and upload handler are canonical in
checker_check_routes.
"""

from flask import Blueprint, abort

bp = Blueprint("checker", __name__)

from checker_save_routes import (  # noqa: E402,F401  (re-exported)
    _create_dataset,
    _form_page,
    claim_pending_contract,
    save,
)
from checker_save_routes import register as register_save_routes  # noqa: E402

from checker_gate import (  # noqa: E402,F401  (re-exported)
    _admit,
    _gate,
    _gate_lock,
    _no_store,
    _rate_limited,
    _release,
)

from checker_example_routes import (  # noqa: E402,F401  (re-exported)
    example_page,
    example_sample,
    examples_index,
)
from checker_example_routes import register as register_example_routes  # noqa: E402

from checker_check_routes import (  # noqa: E402,F401  (re-exported)
    _check_upload,
    check,
)
from checker_check_routes import register as register_check_routes  # noqa: E402

bp.after_request(_no_store)



# ---- routes -------------------------------------------------------------------


def landing():
    return _form_page("landing.html")


register_check_routes(bp)


@bp.route("/check/<slug>")
def template_page(slug):
    if slug not in _core.TEMPLATES:
        abort(404)
    return _form_page("check.html", slug)


register_example_routes(bp)


register_save_routes(bp)


from public_pages import (  # noqa: E402,F401  (re-exported)
    _DEFAULT_PUBLIC_HOSTS,
    _PUBLIC_HOSTNAME,
    _public_base_context,
    _public_urls,
    accessibility_page,
    api_docs,
    changelog_page,
    public_base,
    robots,
    sitemap,
)

bp.app_context_processor(_public_base_context)
bp.add_url_rule("/api-docs", view_func=api_docs)
bp.add_url_rule("/accessibility", view_func=accessibility_page)
bp.add_url_rule("/changelog", view_func=changelog_page)
bp.add_url_rule("/robots.txt", view_func=robots)
bp.add_url_rule("/sitemap.xml", view_func=sitemap)



import checker as _core  # noqa: E402  (core helpers, read at call time;
# imported last so either module can be imported first)
