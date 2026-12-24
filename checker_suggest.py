"""Template suggestion for the anonymous checker.

Given only a file's headers, pick the vendor template the file most
likely belongs to, or return None. Headers only, conservative exact
matching; see suggest_template for the full rule set. checker.py
re-exports every name here, so existing callers keep working
unchanged; checker_routes reaches suggest_template through the
checker module object at call time, which resolves to this function.
Patch this module to change suggestion behavior: rebinding a moved
name on checker does not affect this function's own lookups, which
resolve through this module's namespace. The function pickles under
this module path; no persisted function pickles exist in the app, so
rollback exposure is transient in-process references only.
"""

import collections

from checker_templates import TEMPLATES


# Klaviyo has no single must-have column: any one identifier column will
# do, matching the template's own import rule.
_SUGGESTION_IDENTIFIERS = {
    "klaviyo-list": {"email", "email address", "phone number", "external id"},
}
_SUGGESTION_MIN_MATCHED = 4
_SUGGESTION_MIN_FILE_COVERAGE = 0.6


def suggest_template(header):
    """Suggest a vendor template from file headers, or return None.

    Conservative, headers only, exact case-insensitive name matches (the
    same matching the template check itself uses). A template is
    suggested only when all of these hold:

    - every must-have column is present (Klaviyo: at least one
      identifier column instead),
    - at least 4 headers match the template,
    - at least 60% of the file's headers match the template, so most of
      the file is explained by it,
    - the match is distinctive: at least one matched column belongs to
      no other template, or the template matches at least 2 more
      headers than every other template.

    Generic contact files (email, first name, last name, phone) match
    several templates equally and get no suggestion. Returns
    (slug, matched_count, header_count).
    """
    headers = {
        h.strip().strip("\ufeff").strip().casefold()
        for h in header
        if h and h.strip().strip("\ufeff").strip()
    }
    if len(headers) < _SUGGESTION_MIN_MATCHED:
        return None
    column_owners = collections.Counter()
    for tpl in TEMPLATES.values():
        for column in tpl["columns"]:
            column_owners[column["name"].casefold()] += 1
    scored = []
    for slug, tpl in TEMPLATES.items():
        names = {c["name"].casefold() for c in tpl["columns"]}
        matched = headers & names
        must_have = {name.casefold() for name in tpl["must_have"]}
        identifiers = _SUGGESTION_IDENTIFIERS.get(slug)
        must_ok = (
            bool(headers & identifiers)
            if identifiers
            else must_have <= headers
        )
        distinctive = sum(
            1 for name in matched if column_owners[name] == 1
        )
        scored.append((slug, len(matched), distinctive, must_ok))
    scored.sort(key=lambda item: (item[1], item[2]), reverse=True)
    slug, matched, distinctive, must_ok = scored[0]
    second_matched = scored[1][1] if len(scored) > 1 else 0
    if not must_ok or matched < _SUGGESTION_MIN_MATCHED:
        return None
    if matched / len(headers) < _SUGGESTION_MIN_FILE_COVERAGE:
        return None
    if distinctive < 1 and matched - second_matched < 2:
        return None
    if matched == second_matched and distinctive <= scored[1][2]:
        return None
    return slug, matched, len(headers)
