"""Builder page renderer and its draft and error helpers (track SF).

Extracted verbatim from builder_infer_routes.py: the template
and example draft summaries, the error-target helper, and the
builder page renderer itself. builder_infer_routes re-exports
every moved name identically, and builder_routes and the
builder new routes keep importing the renderer through
builder_infer_routes, so callers and patch seams are
unchanged. The dataset inference POST view stays resident in
builder_infer_routes. Patch builder_infer_render for the
renderer and helper bodies; patch builder_infer_routes for
the inference view.
"""

import re

from flask import render_template

import checker
import route_helpers
from builder_forms import ORDERS_CONTRACT, _list_rows, _rule_rows

_issue_create_token = route_helpers.issue_create_token


def _template_draft(slug, variant="full"):
    tpl = checker.TEMPLATES.get(slug)
    if tpl is None:
        return None
    required = checker.template_required_columns(slug) or []
    return {
        "slug": slug,
        "name": tpl["name"],
        "vendor": tpl["vendor"],
        "source": tpl["source"],
        "summary": tpl["summary"],
        "columns": len(tpl["columns"]),
        "required_columns": len(required),
        "variant": variant,
        "variant_columns": (
            len(required) if variant == "required" else len(tpl["columns"])
        ),
        "has_custom_checks": bool(tpl.get("checks")),
    }

def _example_draft(slug):
    ex = checker.EXAMPLES.get(slug)
    if ex is None:
        return None
    return {
        "slug": slug,
        "name": ex["name"],
        "summary": ex["summary"],
        "columns": len(ex["columns"]),
    }

def _builder_error_target(error, prefill):
    """Field id an error-summary link should jump to.

    Keyboard users land on the summary after a failed save;
    the link must take them to the field that needs fixing,
    not leave them tabbing through the whole builder.
    """
    if not error:
        return None
    names = [str(col.get("name") or "")
             for col in (prefill or [])]
    match = re.search(r"Column '([^']+)' is listed twice",
                      error)
    if match:
        hits = [i for i, name in enumerate(names)
                if name == match.group(1)]
        if len(hits) > 1:
            return f"col-name-{hits[1] + 1}"
        if hits:
            return f"col-name-{hits[0] + 1}"
    match = re.match(r"([^:]{1,80}): ", error)
    if match and match.group(1) in names:
        return f"col-name-{names.index(match.group(1)) + 1}"
    if "at least one column" in error:
        return "add-col"
    if "template" in error.lower():
        return "template_pick"
    if "example" in error.lower():
        return "example_pick"
    if "Upload one" in error or "inferred a lot" in error:
        return "inference_file"
    if "name" in error.lower():
        return "dataset_name"
    # Unmapped errors get no field link: a confident link
    # to the wrong field is worse than none.
    return None


def _render_dataset_new(
    error=None,
    prefill=None,
    prefill_rules=None,
    prefill_lists=None,
    dataset_name="orders",
    draft=None,
    contract_origin="manual",
    inference_name="",
    inference_text="",
    template_slug="",
    template_variant="full",
    example_slug="",
    status=200,
    error_link=None,
    create_token=None,
):
    if template_variant not in checker.TEMPLATE_VARIANTS:
        template_variant = "full"
    columns = prefill or ORDERS_CONTRACT["columns"]
    return render_template(
        "dataset_new.html",
        error=error,
        error_link=error_link,
        error_target=_builder_error_target(error, columns),
        prefill=columns,
        prefill_rules=_rule_rows(prefill_rules),
        prefill_lists=_list_rows(prefill_lists),
        dataset_name=dataset_name,
        draft=draft,
        contract_origin=contract_origin,
        inference_name=inference_name,
        inference_text=inference_text,
        templates=checker.TEMPLATES,
        template_slug=template_slug,
        template_variant=template_variant,
        template_draft=_template_draft(template_slug, template_variant),
        examples=checker.EXAMPLES,
        example_slug=example_slug,
        example_draft=_example_draft(example_slug),
        create_token=create_token or _issue_create_token(),
    ), status
