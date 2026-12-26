"""Create-state refusal render for dataset_new (track UL).

Extracted from builder_new_routes.dataset_new: the block that
answers a create-once submission whose state is mismatch,
gone, or expired. Nothing is created or changed on these
paths; the edited values are shown back with the refusal
text and, for a mismatch, a link to the dataset the original
submission created, so creating a separate dataset stays an
explicit submit, never automatic.

The leaf resolves every collaborator (store, the form
renderer, and the prefill helpers) through the
builder_new_routes module object at call time, so patching
those names on builder_new_routes governs this render
exactly as it governed the inline block. Patch
builder_new_refusal.render_create_state_refusal for the
refusal body itself; builder_new_routes calls it through
this module object, so that patch intercepts dataset_new.
The moved block was previously inline, so no old-path
pickle exists for it; it pickles under the
builder_new_refusal path.
"""

from flask import current_app, url_for


def render_create_state_refusal(
    create_state,
    dataset_id,
    form,
    *,
    dataset_name,
    contract_origin,
    template_slug,
    template_variant,
    example_slug,
):
    # Edited retry or deleted original: nothing was
    # created or changed. Show the edited values back
    # with a fresh token so creating a separate
    # dataset is an explicit submit, never automatic.
    if create_state == "mismatch":
        original = builder_new_routes.store.get_dataset(
            current_app.config["DB_PATH"], dataset_id)
        error = (
            "This form was already submitted and "
            f"created \u201c{original['name']}\u201d. "
            "The changes in this retry were not saved. "
            "Open that dataset from your dashboard, or "
            "submit this form again to create a "
            "separate dataset with the values below."
        )
    elif create_state == "expired":
        error = (
            "This form was already submitted more "
            "than seven days ago, so it cannot be "
            "reused. Nothing was created. Check your "
            "dashboard for the dataset it created, or "
            "submit this form again to create a "
            "separate dataset with the values below."
        )
    else:
        error = (
            "This form created a dataset earlier, but "
            "that dataset has since been deleted, so "
            "nothing was restored. Submit this form "
            "again to create a new dataset with the "
            "values below, or leave this page to "
            "cancel."
        )
    error_link = None
    if create_state == "mismatch":
        original = builder_new_routes.store.get_dataset(
            current_app.config["DB_PATH"], dataset_id)
        if original is not None:
            error_link = (
                url_for("dataset_detail",
                        dataset_id=dataset_id),
                f"Open \u201c{original['name']}\u201d",
            )
    return builder_new_routes._render_dataset_new(
        error=error,
        error_link=error_link,
        prefill=builder_new_routes._builder_prefill(form),
        prefill_rules=builder_new_routes._builder_rule_prefill(form),
        prefill_lists=builder_new_routes._builder_list_prefill(form),
        dataset_name=dataset_name,
        contract_origin=contract_origin,
        template_slug=template_slug,
        template_variant=template_variant,
        example_slug=example_slug,
        status=409,
    )


import builder_new_routes  # noqa: E402  (module object; do not move)
