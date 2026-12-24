"""Track OA: draft preview and label text in support_draft_preview.

The preview helpers moved out of support_draft_display.py
into their own leaf; every existing module re-exports the
identical objects, so callers are unchanged.
"""

import pickle
import subprocess
import sys

import pilot
import support_draft_display
import support_draft_preview
import support_drafts
import support_routes

MOVED_FUNCS = (
    "_draft_preview",
    "_draft_label_preview",
    "_draft_label_time",
)
MOVED_CONSTS = (
    "DRAFT_PREVIEW_CHARS",
    "DRAFT_PREVIEW_LINES",
    "DRAFT_LABEL_PREVIEW_CHARS",
)


def test_identity_across_chain():
    for name in MOVED_FUNCS:
        leaf = getattr(support_draft_preview, name)
        assert getattr(support_draft_display, name) is leaf
        assert getattr(support_drafts, name) is leaf
        assert getattr(support_routes, name) is leaf
    for name in ("_draft_label_preview", "_draft_label_time"):
        assert getattr(pilot, name) is getattr(
            support_draft_preview, name)


def test_constants_match_across_chain():
    assert support_draft_preview.DRAFT_PREVIEW_CHARS == 200
    assert support_draft_preview.DRAFT_PREVIEW_LINES == 2
    assert support_draft_preview.DRAFT_LABEL_PREVIEW_CHARS == 60
    for name in MOVED_CONSTS:
        value = getattr(support_draft_preview, name)
        assert getattr(support_draft_display, name) == value
        assert getattr(support_drafts, name) == value
        assert getattr(support_routes, name) == value
    assert pilot.DRAFT_LABEL_PREVIEW_CHARS == (
        support_draft_preview.DRAFT_LABEL_PREVIEW_CHARS)


def test_leaf_isolation():
    code = (
        "import sys; import support_draft_preview; "
        "bad = [m for m in ('support_draft_display', "
        "'support_drafts', 'support_routes', 'app') "
        "if m in sys.modules]; "
        "sys.exit(1 if bad else 0)")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_preview_round_trip():
    preview, truncated = support_draft_preview._draft_preview(
        "only line")
    assert preview == "only line"
    assert truncated is False
    preview, truncated = support_draft_preview._draft_preview(
        "one\ntwo\nthree")
    assert preview == "one\ntwo ..."
    assert truncated is True
    preview, truncated = support_draft_preview._draft_preview(
        "x" * 500)
    assert len(preview) == (
        support_draft_preview.DRAFT_PREVIEW_CHARS + 4)
    assert preview.endswith(" ...")
    assert truncated is True


def test_label_preview_round_trip():
    label = support_draft_preview._draft_label_preview
    assert label("") == "(empty version)"
    assert label(None) == "(empty version)"
    assert label("  hello \n\t world  ") == "hello world"
    long_body = " ".join(["word"] * 40)
    preview = label(long_body)
    assert preview.endswith(" ...")
    assert len(preview) <= (
        support_draft_preview.DRAFT_LABEL_PREVIEW_CHARS + 4)
    # Bidi overrides are dropped from accessible names.
    assert "\u202e" not in label("safe \u202e text")


def test_label_time_round_trip():
    label_time = support_draft_preview._draft_label_time
    assert label_time("2026-12-20 10:00:00") == (
        "2026-12-20 10:00:00 UTC")
    assert label_time("2026-12-20T12:00:00+02:00") == (
        "2026-12-20 10:00:00 UTC")
    assert label_time("garbage") == "time not recorded"
    assert label_time(None) == "time not recorded"


def test_leaf_globals_audit():
    # Every surrounding name the moved bodies read lives
    # in the leaf with the original value.
    for func in (
            support_draft_preview._draft_preview,
            support_draft_preview._draft_label_preview,
            support_draft_preview._draft_label_time):
        assert func.__globals__["DRAFT_PREVIEW_CHARS"] == 200
        assert func.__globals__["DRAFT_PREVIEW_LINES"] == 2
        assert func.__globals__[
            "DRAFT_LABEL_PREVIEW_CHARS"] == 60
        assert func.__globals__["datetime"] is not None


def test_label_preview_edges():
    label = support_draft_preview._draft_label_preview
    # Empty only after whitespace collapsing or stripping.
    assert label("   \n  ") == "(empty version)"
    assert label("\u202e\u202c") == "(empty version)"
    # Exactly at the cap: kept whole, no ellipsis.
    assert label("a" * 60) == "a" * 60
    # A second word that would cross the cap is dropped.
    assert label("a" * 30 + " " + "b" * 30) == (
        "a" * 30 + " ...")


def test_time_and_preview_edges():
    label_time = support_draft_preview._draft_label_time
    assert label_time("2026-12-20T08:00:00-02:00") == (
        "2026-12-20 10:00:00 UTC")
    assert label_time("2026-12-20T10:00:00Z") == (
        "2026-12-20 10:00:00 UTC")
    assert label_time("2026-12-20T10:00:00.500000+00:00") == (
        "2026-12-20 10:00:00 UTC")
    assert label_time("2026-13-40 10:00:00") == (
        "time not recorded")
    preview = support_draft_preview._draft_preview
    assert preview("x" * 200) == ("x" * 200, False)
    text, truncated = preview("x" * 201)
    assert truncated is True and len(text) == 204
    assert preview("one\r\ntwo\r\nthree") == (
        "one\ntwo ...", True)
    assert preview("one\ntwo\n") == ("one\ntwo ...", True)


def test_pickle_paths():
    func = support_draft_preview._draft_preview
    assert pickle.loads(pickle.dumps(func)) is func
    old = pickle.loads(b"csupport_draft_display\n_draft_preview\n.")
    assert old is func
    old_label = pickle.loads(
        b"csupport_drafts\n_draft_label_preview\n.")
    assert old_label is support_draft_preview._draft_label_preview
