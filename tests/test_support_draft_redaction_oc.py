"""Track OC pins: secret redaction lives in support_draft_redaction.

The redaction group (MAX_BODY, _SECRET_PATTERNS,
redact_secrets) moved out of support_draft_parking into its
own leaf; every existing binding must keep resolving to the
identical objects, and redaction behavior is unchanged.
"""

import pickle
import subprocess
import sys

import support_draft_parking
import support_draft_redaction
import support_drafts
import support_routes


def test_identity_across_chain():
    assert support_draft_parking.redact_secrets is \
        support_draft_redaction.redact_secrets
    assert support_drafts.redact_secrets is \
        support_draft_redaction.redact_secrets
    assert support_routes.redact_secrets is \
        support_draft_redaction.redact_secrets
    assert support_draft_parking.MAX_BODY is \
        support_draft_redaction.MAX_BODY
    assert support_drafts.MAX_BODY is \
        support_draft_redaction.MAX_BODY
    assert support_draft_parking._SECRET_PATTERNS is \
        support_draft_redaction._SECRET_PATTERNS
    assert support_drafts._SECRET_PATTERNS is \
        support_draft_redaction._SECRET_PATTERNS


def test_max_body_value():
    assert support_draft_redaction.MAX_BODY == 4000


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import support_draft_redaction\n"
        "assert 'support_draft_parking' not in sys.modules\n"
        "assert 'support_drafts' not in sys.modules\n"
        "assert 'support_routes' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_redact_share_link():
    text = "broken file at /share/abcdefgh12345678 please"
    assert support_draft_redaction.redact_secrets(text) == \
        "broken file at [redacted] please"


def test_redact_token_shapes():
    assert support_draft_redaction.redact_secrets(
        "key is sk-abcdefgh1234 ok") == "key is [redacted] ok"
    long_token = "x" * 40
    assert support_draft_redaction.redact_secrets(
        "t " + long_token) == "t [redacted]"


def test_redact_leaves_plain_text():
    text = "the export dropped three rows again"
    assert support_draft_redaction.redact_secrets(text) == text


def test_pickle_by_leaf_path():
    fn = pickle.loads(pickle.dumps(
        support_draft_redaction.redact_secrets))
    assert fn is support_draft_redaction.redact_secrets


def test_old_path_pickle_resolves_through_reexport():
    payload = b"csupport_draft_parking\nredact_secrets\n."
    assert pickle.loads(payload) is \
        support_draft_redaction.redact_secrets
    payload = b"csupport_drafts\nredact_secrets\n."
    assert pickle.loads(payload) is \
        support_draft_redaction.redact_secrets
