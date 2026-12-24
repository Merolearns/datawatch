"""Track QN pins: JSON content sniffing in the json_sniff leaf.

_json_text and sniff_json_kind moved verbatim from json_parsers into
json_sniff; json_parsers re-exports both, and parsers and engine
re-export them onward. parse_json_bytes resolves both names through
json_parsers module globals, so patching them on json_parsers still
intercepts the parse path; the leaf-internal decode resolves through
json_sniff globals instead.
"""

import pickle
import subprocess
import sys

import pytest

import engine
import json_parsers
import json_sniff
import parsers


def test_reexport_identity():
    assert json_parsers.sniff_json_kind is json_sniff.sniff_json_kind
    assert json_parsers._json_text is json_sniff._json_text
    assert parsers.sniff_json_kind is json_sniff.sniff_json_kind
    assert parsers._json_text is json_sniff._json_text
    assert engine.sniff_json_kind is json_sniff.sniff_json_kind
    assert engine._json_text is json_sniff._json_text


def test_module_home():
    assert json_sniff.sniff_json_kind.__module__ == "json_sniff"
    assert json_sniff._json_text.__module__ == "json_sniff"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import json_sniff\n"
        "assert 'json_parsers' not in sys.modules\n"
        "assert 'parsers' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
        "print(json_sniff.sniff_json_kind(b'[{\"a\": 1}]'))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "json"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(json_sniff.sniff_json_kind)
    assert pickle.loads(blob) is json_sniff.sniff_json_kind
    blob = pickle.dumps(json_sniff._json_text)
    assert pickle.loads(blob) is json_sniff._json_text


def test_old_path_pickle_resolves_through_reexport():
    for name in ("sniff_json_kind", "_json_text"):
        old = ("cjson_parsers\n%s\n." % name).encode()
        assert pickle.loads(old) is getattr(json_sniff, name)


def test_sniff_kinds():
    assert json_sniff.sniff_json_kind(b'[{"a": 1}]') == "json"
    assert json_sniff.sniff_json_kind(b'  [{"a": 1}]') == "json"
    assert json_sniff.sniff_json_kind(b'{"a": 1}\n{"a": 2}\n') == "ndjson"
    assert json_sniff.sniff_json_kind(b'{"a": 1}') == "ndjson"
    assert json_sniff.sniff_json_kind(b"a,b\n1,2\n") is None
    assert json_sniff.sniff_json_kind(b"") is None
    assert json_sniff.sniff_json_kind(b"[1, 2") == "json"


def test_json_text_decode():
    assert json_sniff._json_text(b'{"a": 1}') == '{"a": 1}'
    assert json_sniff._json_text(b'\xef\xbb\xbf{"a": 1}') == '{"a": 1}'
    with pytest.raises(ValueError):
        json_sniff._json_text(b'{"a": "\x001"}')
    with pytest.raises(ValueError):
        json_sniff._json_text(b"\xff\xfe{")


def test_parse_round_trip_both_kinds():
    header, rows, kind = json_parsers.parse_json_bytes(
        b'[{"a": 1, "b": "x"}, {"a": 2}]'
    )
    assert (header, kind) == (["a", "b"], "json")
    assert rows == [{"a": "1", "b": "x"}, {"a": "2", "b": ""}]
    header, rows, kind = json_parsers.parse_json_bytes(
        b'{"a": 1}\n{"a": 2}\n'
    )
    assert (header, kind) == (["a"], "ndjson")
    assert rows == [{"a": "1"}, {"a": "2"}]


def test_patch_on_json_parsers_intercepts_parse(monkeypatch):
    monkeypatch.setattr(json_parsers, "sniff_json_kind", lambda data: None)
    with pytest.raises(ValueError):
        json_parsers.parse_json_bytes(b'[{"a": 1}]')


def test_patch_on_leaf_governs_leaf_sniff(monkeypatch):
    monkeypatch.setattr(json_sniff, "_json_text", lambda data: "[]")
    assert json_sniff.sniff_json_kind(b'{"a": 1}') == "json"


def test_patch_on_json_parsers_text_does_not_reach_leaf(monkeypatch):
    # Documented asymmetry: the leaf resolves its own _json_text.
    monkeypatch.setattr(json_parsers, "_json_text", lambda data: "[]")
    assert json_sniff.sniff_json_kind(b'{"a": 1}') == "ndjson"
