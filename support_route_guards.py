"""Support route access guards (track QP).

Extracted verbatim from support_routes.py (the database path
helper and the login/admin guard decorators every support
route is wrapped in) with no behavior change: same redirect
targets, same session checks, same 404 for non-admins.
support_routes.py re-exports the moved names so every
existing caller is unchanged, and pilot.py re-exports them
onward identically. Patch support_route_guards for the
moved names: patching support_routes.store no longer
affects _admin_required, which binds store here from its
canonical home. This module never imports support_routes,
so it can be imported first.
"""

import functools

from flask import (
    abort,
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import store


def _db():
    return current_app.config["DB_PATH"]


def _login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.method == "GET":
                return redirect(
                    url_for("login", next=request.full_path.rstrip("?"))
                )
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def _admin_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = store.get_user_by_id(_db(), session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        return view(*args, **kwargs)

    return wrapped
