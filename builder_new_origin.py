"""Contract-origin resolution for the new-dataset POST (track ST).

Extracted verbatim from builder_new_routes.dataset_new: the
block that reads template_slug, template_variant, and
example_slug from the submitted form, clamps the variant to
checker.TEMPLATE_VARIANTS, and resolves contract_origin to
one of template, example, inferred, or manual, clearing the
fields that do not apply to the chosen origin. It returns the
4-tuple (contract_origin, template_slug, template_variant,
example_slug) the view then threads through every render and
the create call.

builder_new_routes re-exports resolve_contract_origin by
import binding and dataset_new resolves its own imported
binding, so patching builder_new_routes.resolve_contract_origin
governs the view; patching this leaf's attribute does not
rebind the resident (zero existing patch sites on the new
name, grep-verified). The leaf binds checker, the identical
module object builder_new_routes binds. The moved function
pickles under the builder_new_origin path, which did not
exist before (the block was previously inline, so no old-path
pickle pin applies; no persisted function pickles are known
in the app).
"""

import checker


def resolve_contract_origin(form):
    template_slug = form.get("template_slug", "")
    template_variant = form.get("template_variant", "full")
    example_slug = form.get("example_slug", "")
    if template_variant not in checker.TEMPLATE_VARIANTS:
        template_variant = "full"
    if (
        form.get("contract_origin") == "template"
        and template_slug in checker.TEMPLATES
    ):
        contract_origin = "template"
        example_slug = ""
    elif (
        form.get("contract_origin") == "example"
        and example_slug in checker.EXAMPLES
    ):
        contract_origin = "example"
        template_slug = ""
        template_variant = "full"
    elif form.get("contract_origin") == "inferred":
        contract_origin = "inferred"
        template_slug = ""
        template_variant = "full"
        example_slug = ""
    else:
        contract_origin = "manual"
        template_slug = ""
        template_variant = "full"
        example_slug = ""
    return (
        contract_origin,
        template_slug,
        template_variant,
        example_slug,
    )
