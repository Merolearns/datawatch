"""Admin ops step-up retry form (track LO).

Extracted verbatim from admin_ops_reauth.py: the form that
rebuilds a submitted ops action with its values kept, so a
failed or locked password check does not lose the operator's
entries. admin_ops_reauth re-exports the name and the re-auth
gate calls it unchanged. admin_ops_retry_form is canonical
for patching this function.
"""

from flask import request
from flask_wtf.csrf import generate_csrf
from markupsafe import escape


def _ops_retry_form(action, locked=False):
    """Rebuild the submitted ops form with its values
    kept (track BX), so a failed or locked password
    check does not lose the snooze length or the
    corrected date and reason. The password field is
    always blank."""
    token = escape(generate_csrf())
    if action == "reset_mail_circuit":
        return (
            '<form method="post" '
            'action="/admin/ops/reset-mail-circuit">'
            '<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            "<p>Reset the mail pause. Dropped mail "
            "is not resent.</p>"
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            + ("disabled" if locked else "required")
            + "></label> "
            '<button type="submit"'
            + (" disabled" if locked else "")
            + ">Reset mail pause"
            "</button></p></form>")
    if action == "snooze":
        days = request.form.get("days", "")
        radios = "".join(
            '<label><input type="radio" name="days" '
            f'value="{value}"'
            + (" checked" if days == str(value)
               else "")
            + f"> {value} day"
            + ("s" if value > 1 else "")
            + "</label> "
            for value in (1, 3, 7))
        return (
            '<form method="post" '
            'action="/admin/ops/snooze">'
            '<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            f"<p>Snooze for {radios}</p>"
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            + ("disabled" if locked else "required")
            + "></label> "
            '<button type="submit"'
            + (" disabled" if locked else "")
            + ">Snooze alert"
            "</button></p></form>")
    return (
        '<form method="post" '
        'action="/admin/ops/correct-since">'
        '<input type="hidden" name="csrf_token" '
        f'value="{token}">'
        '<p><label>Corrected date '
        '<input type="date" name="corrected_since" '
        'value="'
        + str(escape(request.form.get(
            "corrected_since", "")))
        + '" required></label> '
        "<label>Reason "
        '<input type="text" name="reason" '
        'maxlength="200" value="'
        + str(escape(request.form.get("reason", "")))
        + '" required></label></p>'
        '<p><label>Confirm your password '
        '<input type="password" name="password" '
        'autocomplete="current-password" '
        + ("disabled" if locked else "required")
        + "></label> "
        '<button type="submit"'
        + (" disabled" if locked else "")
        + ">Save correction"
        "</button></p></form>")
