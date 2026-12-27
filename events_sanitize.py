"""Measurement property sanitizing helpers (track VJ).

Extracted verbatim from events_schema: slug, which accepts only
product-defined template and example slugs (plus the two fixed
labels), and sanitize, which filters one event's properties down to
the keys its schema declares, keeping a value only when it matches
the rule for its key. events_schema re-exports slug here by import
binding, so identity holds at every hop (this module's slug is the
events_schema attribute is the events attribute), and it keeps a
thin sanitize wrapper under the original name because a track VG pin
holds sanitize's module home on events_schema; the wrapper delegates
here through this module object, so the behavior is this body.

sanitize reads the SCHEMA and ENUMS tables and the slug validator
through the events_schema module object at call time, resolved by the
import at the bottom of this module, so patching events_schema.SCHEMA,
events_schema.ENUMS, or events_schema.slug governs this body exactly
as it did when it was inline. Patch this module for the sanitize body
itself. Patching sanitize on events_schema replaces only the wrapper
binding, and rebinding a name here does not rebind events_schema.
The converse is deliberate and pinned: this body reads those three
names only through the events_schema module object, so setting
SCHEMA, ENUMS, or slug attributes on this module does not govern
sanitize. The body has no other global dependency; in particular it
never uses the resident anon_hash.

The moved functions pickle under this module's path; old-path pickles
naming events_schema resolve through its re-export bindings, and the
events_schema sanitize wrapper still pickles under its own original
path. No application module uses pickle at runtime. No client data belongs in this module:
sanitize only ever keeps bucketed values, enum labels, and
product-defined slugs, never file names, cell values, or emails.
"""


def slug(value):
    # Only product-defined slugs are accepted, never arbitrary client strings.
    import checker

    return (
        value
        if value in checker.TEMPLATES
        or value in checker.EXAMPLES
        or value in ("inferred", "unknown")
        else None
    )


def sanitize(event_type, properties):
    if event_type not in _events_schema_module.SCHEMA:
        raise ValueError("Unknown measurement event")
    clean = {}
    for key, value in properties.items():
        if key not in _events_schema_module.SCHEMA[event_type]:
            continue
        if value is None:
            clean[key] = None
        elif key == "is_first_contract" and type(value) is bool:
            clean[key] = value
        elif key == "template_slug" and isinstance(value, str) and _events_schema_module.slug(value):
            clean[key] = value
        elif (
            key == "utm_source"
            and isinstance(value, str)
            and value
            in (
                "google",
                "bing",
                "duckduckgo",
                "linkedin",
                "facebook",
                "twitter",
                "x",
                "reddit",
                "newsletter",
                "pilot",
                "organic",
            )
        ):
            clean[key] = value
        elif key in _events_schema_module.ENUMS and type(value) is str and value in _events_schema_module.ENUMS[key]:
            clean[key] = value
    return clean


# Bottom import, do not move above the function definitions:
# events_schema imports this module for its re-export and wrapper,
# and sanitize resolves its tables and slug validator through the
# module object at call time.
import events_schema as _events_schema_module  # noqa: E402
