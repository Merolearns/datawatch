"""Dataset clone route extracted from trust.py (track JV).

register() wires the clone route with the resident owned() helper and
render_dataset injected, preserving URL, method, endpoint, and order.
Patch trust_clone_routes names for the moved helpers; trust re-exports
register_clone_routes identically.
"""

from flask import (
    abort, current_app, redirect, render_template, request, session, url_for,
)

import store


def register(app, db_path, login_required, render_dataset, owned):
    def _secret_ring_kwargs():
        # Live cutoff (track BP): past fourteen days the
        # previous secret stops verifying in this running
        # process too, not only at the next restart.
        return {
            "previous_secret":
                store.previous_secret_for_verification(
                    current_app.config["DB_PATH"],
                    current_app.config.get(
                        "SECRET_KEY_PREVIOUS", ""),
                    current_app.config.get(
                        "SECRET_KEY_PREVIOUS_SINCE", ""),
                    override=current_app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE",
                        False),
                    override_until=current_app.config.get(
                        "SECRET_KEY_PREVIOUS_OVERRIDE_"
                        "UNTIL", ""),
                    previous_key_id=current_app.config.get(
                        "SECRET_KEY_PREVIOUS_ID",
                        store.DEFAULT_PREVIOUS_KEY_ID)),
            "key_id": current_app.config.get(
                "SECRET_KEY_ID", store.DEFAULT_KEY_ID),
            "previous_key_id": current_app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
        }

    def _stale_legit_clone_token(raw_token):
        secret = current_app.config["SECRET_KEY"]
        user_id = session["user_id"]
        if store.valid_create_token(
                secret, user_id, raw_token,
                **_secret_ring_kwargs()):
            return True
        epoch = session.get("session_epoch", "")
        current = session.get("session_version", 0)
        if not isinstance(current, int):
            return False
        for version in range(current - 1,
                             max(-1, current - 11), -1):
            if store.valid_create_token(
                    secret, user_id, raw_token,
                    epoch=f"{epoch}:{version}",
                    **_secret_ring_kwargs()):
                return True
        return False

    def dataset_clone(dataset_id):
        raw_token = request.form.get("create_token", "")
        epoch = (
            f"{session.get('session_epoch', '')}:"
            f"{session.get('session_version', 0)}"
        )
        token = store.valid_create_token(
            current_app.config["SECRET_KEY"], session["user_id"],
            raw_token, epoch=epoch, **_secret_ring_kwargs(),
        )
        unverified = False
        if raw_token and not token:
            if store.create_token_claimed(
                    db_path, session["user_id"], raw_token):
                # Claimed before a password change: the replay
                # still answers, only unclaimed tokens die.
                token = raw_token
            elif _stale_legit_clone_token(raw_token):
                # Genuinely issued under an older password
                # generation: a stale tab, not an attack.
                unverified = True
                current_app.logger.info(
                    "event=stale_epoch_create_token user_id=%s",
                    session["user_id"])
            else:
                unverified = True
                count = store.record_invalid_create_token(
                    db_path, session["user_id"])
                current_app.logger.warning(
                    "event=invalid_create_token user_id=%s "
                    "count=%s", session["user_id"], count)
                if count > store.INVALID_CREATE_TOKEN_LIMIT:
                    return render_dataset(
                        owned(dataset_id),
                        "This account has submitted too many "
                        "forms that could not be verified, "
                        "so this clone was not made and "
                        "nothing was cloned. Wait 15 "
                        "minutes, then reload this page and "
                        "submit the clone again.",
                    ), 429
        try:
            new_id, create_state = store.clone_dataset_once(
                db_path, dataset_id, session["user_id"],
                request.form.get("new_name"), token,
                secret=current_app.config["SECRET_KEY"],
                **_secret_ring_kwargs(),
            )
        except ValueError as exc:
            return render_dataset(owned(dataset_id), str(exc)), 400
        if create_state == "missing" or new_id is None:
            abort(404)
        source = store.get_dataset(db_path, dataset_id)
        if create_state in ("mismatch", "gone", "expired") \
                and (source is None
                     or source["user_id"] != session["user_id"]):
            # The source is gone, so there is no dataset page
            # to re-render; a plain conflict page still says
            # nothing was created and where to go next.
            created = store.get_dataset(db_path, new_id)
            if created is not None and \
                    created["user_id"] == session["user_id"]:
                link = (
                    url_for("dataset_detail", dataset_id=new_id),
                    f"Open \u201c{created['name']}\u201d",
                )
            else:
                link = ("/", "Return to your datasets")
            return render_template(
                "error.html", status=409,
                title="That clone form cannot be reused",
                message=(
                    "This clone form was already submitted, "
                    "and its source dataset no longer exists, "
                    "so nothing was cloned or restored. "
                    "Check your dashboard for the copy it "
                    "created."),
                link=link,
                focus_heading=True,
            ), 409
        if create_state == "expired":
            return render_dataset(
                owned(dataset_id),
                "This clone form was already submitted more "
                "than seven days ago, so it cannot be "
                "reused. Nothing was cloned. Check your "
                "dashboard for the copy it created, or "
                "submit the clone again to create a "
                "separate copy.",
            ), 409
        if create_state == "mismatch":
            original = store.get_dataset(db_path, new_id)
            return render_dataset(
                owned(dataset_id),
                "This clone form was already submitted and "
                f"created \u201c{original['name']}\u201d. The "
                "name or contract in this retry is different, "
                "so nothing was cloned. Open that dataset "
                f"from your dashboard (it is at "
                f"/datasets/{new_id}), or submit the clone "
                "again to create a separate copy; the first "
                "copy stays as it is either way.",
                error_link=(
                    url_for("dataset_detail", dataset_id=new_id),
                    f"Open \u201c{original['name']}\u201d",
                ),
            ), 409
        if create_state == "gone":
            return render_dataset(
                owned(dataset_id),
                "This clone form created a dataset earlier, "
                "but that dataset has since been deleted, so "
                "nothing was restored. Submit the clone "
                "again to create a new copy, or leave this "
                "page to cancel.",
            ), 409
        if create_state == "replay":
            return redirect(url_for(
                "dataset_detail", dataset_id=new_id,
                notice="already-cloned"))
        if unverified:
            return redirect(url_for(
                "dataset_detail", dataset_id=new_id,
                notice="unverified-form"))
        return redirect(url_for("dataset_detail", dataset_id=new_id))

    app.add_url_rule(
        "/datasets/<int:dataset_id>/clone",
        view_func=login_required(dataset_clone),
        methods=["POST"],
    )
