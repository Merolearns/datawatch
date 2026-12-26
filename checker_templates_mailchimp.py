"""Mailchimp audience row checks for the free checker (track TM).

The Mailchimp audience template's extra row checks, extracted from
checker_templates_crm. checker_templates_crm keeps a thin wrapper
under the original name, because a pre-existing pin holds the
registry entry's checks module home on checker_templates_crm, and
the registry keeps binding that wrapper. The wrapper delegates
through this module object at call time.

Patching, stated exactly: patch checker_templates_mailchimp for
the check body (patching the leaf attribute governs the wrapper,
which resolves through this module object). Patching
checker_templates_crm._mailchimp_checks replaces only that wrapper
binding; it does not rebind this leaf, the checker_templates or
checker facades, or the registry entry, which all keep the wrapper
object they already hold. The shared _violation helper is patched
on checker_templates_crm only; this leaf binds no helper names, so
patching a same-named helper here has no effect.

This leaf is a deliberate cycle participant with
checker_templates_crm via the bottom import below: cycle safety is
claimed only for fresh-interpreter import in both orders, which the
track TM pins cover. importlib.reload of either module is
unsupported; no application code reloads either module.
"""

# The function definition comes first; the crm import at the bottom
# resolves the shared _violation helper through the
# checker_templates_crm module object at call time, so the
# canonical patch home for the helper governs this body exactly as
# it governs the resident checks. Do not move that import.


def _mailchimp_checks(rows, out=None):
    out = [] if out is None else out
    for i, row in enumerate(rows, 1):
        email = row.get("Email Address", "").strip().casefold()
        local = email.split("@", 1)[0]
        if local in ("postmaster", "noreply", "no-reply", "abuse"):
            out.append(
                checker_templates_crm._violation(
                    i,
                    "Email Address",
                    "mailchimp_role_address",
                    "Mailchimp removes role-based addresses from imports",
                    row.get("Email Address", ""),
                )
            )
        for col in ("First Name", "Last Name"):
            value = row.get(col, "")
            if len(value.encode("utf-8")) > 255:
                out.append(
                    checker_templates_crm._violation(
                        i,
                        col,
                        "mailchimp_text_length",
                        f"{col} is over 255 bytes and Mailchimp clips it",
                        value[:80],
                    )
                )
    return out, len(rows) * 3


import checker_templates_crm  # noqa: E402  (bottom import, do not move)
