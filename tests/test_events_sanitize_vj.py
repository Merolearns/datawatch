"""Track VJ pins: slug and the sanitize body in events_sanitize.

events_schema re-exports slug by import binding and keeps a thin
sanitize wrapper under the original name (a track VG pin holds the
wrapper's module home on events_schema); the wrapper delegates to
the leaf body through the leaf module object at call time. The leaf
reads the SCHEMA and ENUMS tables and the slug validator through
the events_schema module object at call time, so patches on
events_schema govern the leaf body exactly as they governed the
inline original. Pickle pins use the standard pickle API at
protocol 2 only.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import checker
import events
import events_sanitize
import events_schema

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_SLUG = sorted(checker.TEMPLATES)[0]
EXAMPLE_SLUG = sorted(checker.EXAMPLES)[0]


def _run_fresh(code):
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_slug_identity_at_every_hop():
    assert events_sanitize.slug is events_schema.slug
    assert events_schema.slug is events.slug


def test_slug_module_home_is_leaf():
    assert events_sanitize.slug.__module__ == "events_sanitize"
    assert events_schema.slug.__module__ == "events_sanitize"


def test_sanitize_wrapper_identity_and_homes():
    assert events.sanitize is events_schema.sanitize
    assert events_schema.sanitize.__module__ == "events_schema"
    assert events_sanitize.sanitize.__module__ == "events_sanitize"
    assert events_sanitize.sanitize is not events_schema.sanitize


def test_leaf_isolation_subprocess():
    out = _run_fresh(
        "import sys\n"
        "import events_sanitize\n"
        "assert 'events_schema' in sys.modules\n"
        "assert 'events' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "print('isolated')\n"
    )
    assert "isolated" in out


def test_import_orders_subprocess():
    out = _run_fresh(
        "import events_sanitize\n"
        "import events_schema\n"
        "assert events_sanitize.slug('inferred') == 'inferred'\n"
        "clean = events_schema.sanitize('price_stated', {'response': 'no'})\n"
        "assert clean == {'response': 'no'}, clean\n"
        "print('order-a')\n"
    )
    assert "order-a" in out
    out = _run_fresh(
        "import events_schema\n"
        "import events_sanitize\n"
        "clean = events_sanitize.sanitize('price_stated', {'response': 'no'})\n"
        "assert clean == {'response': 'no'}, clean\n"
        "print('order-b')\n"
    )
    assert "order-b" in out


def test_pickle_leaf_path_protocol2():
    for fn in (events_sanitize.slug, events_sanitize.sanitize):
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def test_pickle_wrapper_old_path_protocol2():
    restored = pickle.loads(pickle.dumps(events_schema.sanitize, protocol=2))
    assert restored is events_schema.sanitize


def test_slug_battery():
    assert events_schema.slug(TEMPLATE_SLUG) == TEMPLATE_SLUG
    assert events_schema.slug(EXAMPLE_SLUG) == EXAMPLE_SLUG
    assert events_schema.slug("inferred") == "inferred"
    assert events_schema.slug("unknown") == "unknown"
    assert events_schema.slug("not-a-product-slug") is None
    assert events_schema.slug("") is None
    assert events_schema.slug(None) is None


def test_sanitize_battery():
    clean = events_schema.sanitize(
        "checker_page_view",
        {
            "page": "landing",
            "template_slug": TEMPLATE_SLUG,
            "referrer_class": "search",
            "utm_source": "google",
            "not_a_key": "dropped",
        },
    )
    assert clean == {
        "page": "landing",
        "template_slug": TEMPLATE_SLUG,
        "referrer_class": "search",
        "utm_source": "google",
    }
    # Enum membership is enforced per key.
    assert events_schema.sanitize("checker_page_view", {"page": "bogus"}) == {}
    # A non-product slug is refused, an off-list utm_source is refused.
    assert events_schema.sanitize(
        "signup_completed", {"template_slug": "made-up"}
    ) == {}
    assert events_schema.sanitize(
        "checker_page_view", {"utm_source": "myspace"}
    ) == {}
    # None values pass through for declared keys.
    assert events_schema.sanitize("checker_page_view", {"page": None}) == {
        "page": None
    }
    # is_first_contract keeps only real bools.
    assert events_schema.sanitize(
        "contract_saved", {"is_first_contract": True}
    ) == {"is_first_contract": True}
    assert events_schema.sanitize("contract_saved", {"is_first_contract": 1}) == {}


def test_sanitize_unknown_event_raises():
    with pytest.raises(ValueError, match="Unknown measurement event"):
        events_schema.sanitize("private_event", {})


def test_wrapper_matches_leaf_battery():
    cases = [
        ("contract_saved", {"is_first_contract": False, "origin": "clone"}),
        ("price_stated", {"response": "maybe", "amount_bucket": "0"}),
        ("checker_run_completed", {"file_type": "xlsx", "row_bucket": "0"}),
        ("share_link_opened", {"open_kind": "repeat", "viewer_kind": "owner"}),
    ]
    for event_type, props in cases:
        assert events_schema.sanitize(event_type, dict(props)) == (
            events_sanitize.sanitize(event_type, dict(props))
        )


def test_patch_schema_table_governs(monkeypatch):
    fake_schema = {"unit_event": ("page",)}
    monkeypatch.setattr(events_schema, "SCHEMA", fake_schema)
    assert events_schema.sanitize("unit_event", {"page": None, "x": None}) == {
        "page": None
    }
    with pytest.raises(ValueError):
        events_schema.sanitize("checker_page_view", {"page": "landing"})


def test_patch_enums_table_governs(monkeypatch):
    fake_enums = dict(events_schema.ENUMS)
    fake_enums["page"] = ("landing",)
    monkeypatch.setattr(events_schema, "ENUMS", fake_enums)
    assert events_schema.sanitize("checker_page_view", {"page": "landing"}) == {
        "page": "landing"
    }
    assert events_schema.sanitize("checker_page_view", {"page": "checker"}) == {}


def test_patch_schema_slug_governs_sanitize(monkeypatch):
    monkeypatch.setattr(events_schema, "slug", lambda value: None)
    assert events_schema.sanitize(
        "signup_completed", {"template_slug": TEMPLATE_SLUG}
    ) == {}


def test_patch_leaf_slug_governs_nothing_on_resident(monkeypatch):
    monkeypatch.setattr(events_sanitize, "slug", lambda value: None)
    # The resident binding and the sanitize slug seam both read the
    # events_schema binding, not the leaf attribute.
    assert events_schema.slug(TEMPLATE_SLUG) == TEMPLATE_SLUG
    assert events_schema.sanitize(
        "signup_completed", {"template_slug": TEMPLATE_SLUG}
    ) == {"template_slug": TEMPLATE_SLUG}


def test_patch_leaf_sanitize_governs_wrapper(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        events_sanitize, "sanitize", lambda event_type, properties: sentinel
    )
    assert events_schema.sanitize("price_stated", {"response": "no"}) is sentinel
    assert events.sanitize("price_stated", {"response": "no"}) is sentinel


def test_wrapper_signature_and_doc_match_leaf():
    import inspect

    assert inspect.signature(events_schema.sanitize) == inspect.signature(
        events_sanitize.sanitize
    )
    assert str(inspect.signature(events_schema.sanitize)) == "(event_type, properties)"
    # The original carried no docstring; neither does the wrapper or the leaf.
    assert events_schema.sanitize.__doc__ is None
    assert events_sanitize.sanitize.__doc__ is None


def test_events_record_binds_wrapper():
    import events_record

    assert events_record.sanitize is events_schema.sanitize


def test_patch_leaf_tables_do_not_govern(monkeypatch):
    # Deliberate inversion, pinned: the leaf body reads the tables only
    # through the events_schema module object, so attributes set on
    # the leaf itself are not consulted.
    monkeypatch.setattr(
        events_sanitize, "SCHEMA", {"unit_event": ("page",)}, raising=False
    )
    monkeypatch.setattr(events_sanitize, "ENUMS", {}, raising=False)
    assert events_schema.sanitize("checker_page_view", {"page": "landing"}) == {
        "page": "landing"
    }
    with pytest.raises(ValueError):
        events_schema.sanitize("unit_event", {})


def test_sanitize_global_names_exact():
    import dis

    names = {
        instr.argval
        for instr in dis.get_instructions(events_sanitize.sanitize)
        if instr.opname in ("LOAD_GLOBAL", "LOAD_NAME")
    }
    assert names == {
        "ValueError",
        "_events_schema_module",
        "bool",
        "isinstance",
        "str",
        "type",
    }
    # In particular the body never touches the resident anon_hash.
    assert "anon_hash" not in names


def test_old_path_pickle_streams_resolve():
    # Streams produced before the move named events_schema.slug and
    # events_schema.sanitize. They are produced here with the standard
    # pickle API at protocol 2 in a disposable subprocess, with the
    # leaf functions' __module__ temporarily rebound to the old home
    # (the VC simulation precedent); nothing in this process mutates.
    out = _run_fresh(
        "import pickle\n"
        "import events_sanitize\n"
        "import events_schema\n"
        "events_sanitize.slug.__module__ = 'events_schema'\n"
        "events_sanitize.sanitize.__module__ = 'events_schema'\n"
        "print(pickle.dumps(events_sanitize.slug, protocol=2).hex())\n"
        # Pre-move, events_schema.sanitize was the implementation
        # itself; point the old home at the leaf body so the standard
        # API will encode a stream under the old path.
        "events_schema.sanitize = events_sanitize.sanitize\n"
        "print(pickle.dumps(events_sanitize.sanitize, protocol=2).hex())\n"
    )
    slug_hex, sanitize_hex = out.split()
    restored_slug = pickle.loads(bytes.fromhex(slug_hex))
    assert restored_slug is events_sanitize.slug
    assert restored_slug is events_schema.slug
    restored_sanitize = pickle.loads(bytes.fromhex(sanitize_hex))
    # The old sanitize path now lands on the resident wrapper, which
    # delegates to the leaf body; the identity difference is pinned
    # here on purpose rather than hidden.
    assert restored_sanitize is events_schema.sanitize
    assert restored_sanitize is not events_sanitize.sanitize
    assert restored_sanitize("price_stated", {"response": "no"}) == {"response": "no"}


def test_patch_schema_sanitize_replaces_wrapper_only(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        events_schema, "sanitize", lambda event_type, properties: sentinel
    )
    assert events_schema.sanitize("price_stated", {}) is sentinel
    # Names bound at import time keep the original wrapper.
    assert events.sanitize("price_stated", {"response": "no"}) == {"response": "no"}
    assert events_sanitize.sanitize("price_stated", {"response": "no"}) == {
        "response": "no"
    }
