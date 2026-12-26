"""Track TD pins: the incremental object iterator lives in
json_object_stream; json_parsers re-exports it and parse_json_bytes
keeps its behavior, including the decoder built from the
json_parsers module globals."""

import json
import pickle
import subprocess
import sys

import pytest

import json_object_stream
import json_parsers


def _decoder():
    return json.JSONDecoder(
        object_pairs_hook=json_parsers._json_object,
        parse_constant=json_parsers._json_constant,
    )


def test_reexport_identity():
    assert json_parsers.iter_json_objects is json_object_stream.iter_json_objects


def test_module_home():
    assert json_object_stream.iter_json_objects.__module__ == "json_object_stream"


def test_leaf_isolation_subprocess():
    code = (
        "import sys, json_object_stream; "
        "assert 'json_parsers' not in sys.modules; "
        "assert 'parsers' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_pickle_by_leaf_path():
    fn = pickle.loads(pickle.dumps(json_object_stream.iter_json_objects, protocol=2))
    assert fn is json_object_stream.iter_json_objects


def test_array_round_trip():
    values = list(
        json_object_stream.iter_json_objects(
            "json", '[{"a": 1}, {"a": 2}]', _decoder(), 100
        )
    )
    assert values == [{"a": 1}, {"a": 2}]


def test_ndjson_round_trip_skips_blank_lines():
    values = list(
        json_object_stream.iter_json_objects(
            "ndjson", '{"a": 1}\n\n{"a": 2}\n', _decoder(), 100
        )
    )
    assert values == [{"a": 1}, {"a": 2}]


def test_ndjson_scanned_cap_counts_blank_lines():
    with pytest.raises(ValueError, match="scanned"):
        list(
            json_object_stream.iter_json_objects(
                "ndjson", '\n\n{"a": 1}\n', _decoder(), 2
            )
        )


def test_array_scanned_cap():
    with pytest.raises(ValueError, match="scanned rows"):
        list(
            json_object_stream.iter_json_objects(
                "json", '[{"a": 1}, {"a": 2}]', _decoder(), 1
            )
        )


def test_ndjson_bad_line_message():
    with pytest.raises(ValueError, match="Line 2 is not valid JSON"):
        list(
            json_object_stream.iter_json_objects(
                "ndjson", '{"a": 1}\nnope\n', _decoder(), 100
            )
        )


def test_trailing_content_after_array():
    with pytest.raises(ValueError, match="Unexpected content"):
        list(
            json_object_stream.iter_json_objects(
                "json", '[{"a": 1}] extra', _decoder(), 100
            )
        )


def test_parse_json_bytes_round_trip_both_kinds():
    header, rows, kind = json_parsers.parse_json_bytes(b'[{"a": 1}, {"a": 2, "b": "x"}]')
    assert (header, kind) == (["a", "b"], "json")
    assert rows == [{"a": "1", "b": ""}, {"a": "2", "b": "x"}]
    header, rows, kind = json_parsers.parse_json_bytes(b'{"a": 1}\n{"a": 2}\n')
    assert (header, kind) == (["a"], "ndjson")
    assert rows == [{"a": "1"}, {"a": "2"}]


def test_decoder_hooks_still_resolve_through_json_parsers(monkeypatch):
    seen = []
    real = json_parsers._json_object

    def spy(pairs):
        seen.append(pairs)
        return real(pairs)

    monkeypatch.setattr(json_parsers, "_json_object", spy)
    header, rows, kind = json_parsers.parse_json_bytes(b'[{"a": 1}]')
    assert rows == [{"a": "1"}]
    assert seen == [[("a", 1)]]


def test_leaf_patch_does_not_rebind_resident(monkeypatch):
    monkeypatch.setattr(
        json_object_stream, "iter_json_objects", lambda *a: iter(())
    )
    header, rows, kind = json_parsers.parse_json_bytes(b'[{"a": 1}]')
    assert rows == [{"a": "1"}]
