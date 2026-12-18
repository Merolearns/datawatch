"""Beta terms pages and archive (track KD).

Extracted from pilot.py: beta terms version constants, the
archived-terms metadata, the acceptance fingerprint, and the
pilot data terms, beta terms, and archived terms pages.
pilot.py re-exports every name here, so existing callers are
unchanged. Patch pilot_terms_routes for these names;
rebinding them on pilot does not affect leaf-internal calls.
"""

import hashlib

from flask import abort, render_template

import checker


# Bump when beta terms change materially; accounts marked
# required must re-accept before creating another dataset.
BETA_TERMS_VERSION = 2
# Accounts created on or after the cutoff are never
# grandfathered, even if the required marker is missing:
# absence of a row must fail closed, not exempt.
BETA_GATE_CUTOFF = "2026-12-15"
# Grandfathered accounts must accept by this date before
# creating or feeding another dataset.
GRANDFATHER_DEADLINE = "2027-01-15"

# Archived beta terms (track DV): every published version keeps
# an exact-wording page so an acceptance record can point at
# what was shown. Add a row here and a template when the
# version bumps; never edit an archived template wording.
BETA_TERMS_ARCHIVE = {
    1: {"date": "December 13, 2026",
        "template": "beta_terms_v1.html",
        # Golden hash of the archived page wording; a test
        # pins it so an accidental edit cannot rewrite
        # history silently.
        "hash": "66698e05e7a99fe443cce47a7b6038d7785508964"
                "a37080d4e2ac85090082e80"},
    2: {"date": "December 15, 2026",
        # Frozen snapshot, not the live template: a future
        # version edit must not rewrite version 2 history.
        "template": "beta_terms_v2.html",
        # Acceptance fingerprint for this version (beta
        # terms, pilot data terms, acceptance page).
        "hash": "c5392b10a12c2d81725ebdcd1d9bf90cff5180ecb"
                "f75ef6e1845c8e4fa7c7432"},
}
# Acceptance fingerprint recorded before track DV added the
# archive links and reference-code note to the current terms
# page. Substantive wording did not change, so a receipt
# carrying this hash is not "terms changed".
BETA_TERMS_LEGACY_HASH = (
    "81180be8e9eddd629246ac4a76a7c11d95de73a7831604029e"
    "769a7499977401")
# Track DY added a display-only past-deadline note to the
# acceptance page; substantive terms wording unchanged, so
# receipts carrying the pre-DY fingerprint are equivalent.
# Equivalence record (append-only, exact pair, version 2
# only, never transitive): pre-DY 64d6d859... equals DY
# c5392b10... because the only diff is the conditional
# past-deadline display note. A future display edit needs
# its own recorded pair; do not chain equivalence.
BETA_TERMS_LEGACY_HASHES = (
    BETA_TERMS_LEGACY_HASH,
    "64d6d8590094fc1c6fe8becc34b8411ce1ee73e46"
    "d7c1052cb0726b548dbbd36",
)


def _terms_hash():
    import os
    digest = hashlib.sha256()
    base = os.path.join(os.path.dirname(__file__), "templates")
    for name in ("beta_terms.html", "pilot_data_terms.html",
                 "beta_accept.html"):
        try:
            with open(os.path.join(base, name), "rb") as fh:
                digest.update(fh.read())
        except OSError:
            digest.update(name.encode())
    return digest.hexdigest()


def beta_terms_archive_info(version):
    """Archive metadata for one version, or None if unknown.

    The current version fingerprint is the acceptance
    fingerprint (beta terms, pilot data terms, acceptance
    page), so it matches a receipt for that version. Older
    versions predate acceptance recording; their fingerprint
    covers the archived page wording only, and the page says
    so plainly.
    """
    entry = BETA_TERMS_ARCHIVE.get(version)
    if entry is None:
        return None
    if entry.get("hash"):
        digest = entry["hash"]
    elif version == BETA_TERMS_VERSION:
        digest = _terms_hash()
    else:
        import os
        path = os.path.join(
            os.path.dirname(__file__), "templates",
            entry["template"])
        try:
            with open(path, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            digest = ""
    return {
        "version": version,
        "date": entry["date"],
        "template": entry["template"],
        "hash": digest,
        "hash_short": digest[:12],
        "is_current": version == BETA_TERMS_VERSION,
        "url": "/beta-terms/v%d" % version,
    }


def pilot_data_terms():
    from flask import make_response
    resp = make_response(render_template(
        "pilot_data_terms.html",
        canonical_url=checker.public_base()
        + "/pilot-data-terms",
    ))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def beta_terms():
    # Draft pending owner and attorney review: keep it out of
    # search indexes until it is final, so nobody relies on a
    # draft found through search. It stays linked in-product.
    from flask import make_response

    resp = make_response(render_template(
        "beta_terms.html",
        canonical_url=checker.public_base() + "/beta-terms",
        archive=beta_terms_archive_info(BETA_TERMS_VERSION),
    ))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def beta_terms_archive(version):
    # Exact past wording (track DV), noindex like the current
    # draft. Unknown versions are a plain 404: no archive page
    # is invented for a version that never existed.
    from flask import make_response

    info = beta_terms_archive_info(version)
    if info is None:
        abort(404)
    resp = make_response(render_template(
        info["template"],
        canonical_url=checker.public_base() + info["url"],
        archive=info,
    ))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def register(bp):
    """Register the terms pages on the pilot blueprint.

    Called from pilot.py at the original definition position
    so route registration order is unchanged.
    """
    bp.add_url_rule("/pilot-data-terms", view_func=pilot_data_terms)
    bp.add_url_rule("/beta-terms", view_func=beta_terms)
    bp.add_url_rule(
        "/beta-terms/v<int:version>", view_func=beta_terms_archive)
