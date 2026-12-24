"""Support draft secret redaction (track OC).

Extracted verbatim from support_draft_parking.py (the
share-link and token patterns, the body cap, and the
redact_secrets helper) with no behavior change.
support_draft_parking.py re-exports every moved name so
existing callers are unchanged. Patch
support_draft_redaction for the moved names.
"""

import re


MAX_BODY = 4000


_SECRET_PATTERNS = (
    # Share links are bearer credentials; API keys and tokens too.
    re.compile(r"/share/[A-Za-z0-9_-]{16,}(?:[?#][^\s]*)?"),
    re.compile(r"\b(?:sk|api|key|token)[-_][A-Za-z0-9_-]{12,}\b", re.I),
    re.compile(r"\b[A-Za-z0-9_-]{40,}\b"),
)

def redact_secrets(text):
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text
