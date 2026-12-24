"""Track PR pins: template suggestion lives in checker_suggest.

checker.py re-exports the suggestion group (suggest_template and its
three tuning constants) from the leaf, so every existing caller,
including checker_routes reading suggest_template through the checker
module object at call time, keeps the identical objects and behavior.
"""

import builtins
import collections
import dis
import pickle
import subprocess
import sys

import checker
import checker_routes
import checker_suggest
import checker_templates


def test_suggest_template_reexport_identity():
    assert checker.suggest_template is checker_suggest.suggest_template


def test_suggestion_constants_reexport_identity():
    assert (
        checker._SUGGESTION_IDENTIFIERS
        is checker_suggest._SUGGESTION_IDENTIFIERS
    )
    assert checker._SUGGESTION_MIN_MATCHED == checker_suggest._SUGGESTION_MIN_MATCHED
    assert (
        checker._SUGGESTION_MIN_FILE_COVERAGE
        == checker_suggest._SUGGESTION_MIN_FILE_COVERAGE
    )


def test_suggestion_constants_values():
    assert checker_suggest._SUGGESTION_MIN_MATCHED == 4
    assert checker_suggest._SUGGESTION_MIN_FILE_COVERAGE == 0.6
    assert checker_suggest._SUGGESTION_IDENTIFIERS == {
        "klaviyo-list": {
            "email",
            "email address",
            "phone number",
            "external id",
        }
    }


def test_leaf_module_home():
    assert checker_suggest.suggest_template.__module__ == "checker_suggest"


def test_leaf_templates_identity():
    assert checker_suggest.TEMPLATES is checker_templates.TEMPLATES
    assert checker_suggest.TEMPLATES is checker.TEMPLATES


def test_routes_core_seam_identity():
    # checker_routes calls _core.suggest_template(header) at call time;
    # the name it resolves through checker is the leaf function itself.
    assert checker_routes._core is checker
    assert checker_routes._core.suggest_template is checker_suggest.suggest_template


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import checker_suggest\n"
        "assert 'checker' not in sys.modules\n"
        "assert 'checker_routes' not in sys.modules\n"
        "print(checker_suggest.suggest_template(['Email']))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "None"


def test_pickle_by_leaf_path():
    fn = pickle.loads(pickle.dumps(checker_suggest.suggest_template))
    assert fn is checker_suggest.suggest_template


def test_old_path_pickle_resolves_through_reexport():
    fn = pickle.loads(b"cchecker\nsuggest_template\n.")
    assert fn is checker_suggest.suggest_template


def test_full_template_header_round_trip():
    for slug in ("shopify-products", "mailchimp-audience"):
        header = [c["name"] for c in checker_templates.TEMPLATES[slug]["columns"]]
        assert checker.suggest_template(header) == (slug, len(header), len(header))


def test_klaviyo_identifier_round_trip():
    header = [
        c["name"] for c in checker_templates.TEMPLATES["klaviyo-list"]["columns"]
    ]
    assert checker.suggest_template(header) == ("klaviyo-list", 10, 10)


def test_generic_contacts_get_no_suggestion():
    header = ["Email", "First Name", "Last Name", "Phone"]
    assert checker.suggest_template(header) is None
    assert checker_suggest.suggest_template(header) is None


def test_too_few_headers_get_no_suggestion():
    assert checker.suggest_template(["Email", "First Name", "Last Name"]) is None
    assert checker.suggest_template([]) is None


def _loaded_global_names(fn):
    names = set()
    stack = [fn.__code__]
    while stack:
        code = stack.pop()
        for instruction in dis.get_instructions(code):
            if instruction.opname == "LOAD_GLOBAL":
                names.add(instruction.argval)
        for const in code.co_consts:
            if hasattr(const, "co_consts"):
                stack.append(const)
    return names


def test_suggest_template_loads_only_moved_globals():
    # AST identity alone does not cover the function's globals after a
    # move: every non-builtin name it loads must be one of the moved
    # constants, the shared template registry, or the stdlib module it
    # always used, never a leftover facade global.
    loaded = _loaded_global_names(checker_suggest.suggest_template)
    non_builtin = {n for n in loaded if not hasattr(builtins, n)}
    assert non_builtin == {
        "TEMPLATES",
        "_SUGGESTION_IDENTIFIERS",
        "_SUGGESTION_MIN_MATCHED",
        "_SUGGESTION_MIN_FILE_COVERAGE",
        "collections",
    }


def test_suggest_template_globals_resolve_by_identity():
    globals_ = checker_suggest.suggest_template.__globals__
    assert globals_["TEMPLATES"] is checker_templates.TEMPLATES
    assert globals_["_SUGGESTION_IDENTIFIERS"] is checker._SUGGESTION_IDENTIFIERS
    assert globals_["_SUGGESTION_MIN_MATCHED"] == 4
    assert globals_["_SUGGESTION_MIN_FILE_COVERAGE"] == 0.6
    assert globals_["collections"] is collections


def test_below_minimum_matching_headers_get_no_suggestion():
    header = [
        c["name"] for c in checker_templates.TEMPLATES["shopify-products"]["columns"]
    ][:3]
    assert checker.suggest_template(header) is None


def test_coverage_below_threshold_get_no_suggestion():
    header = [
        c["name"] for c in checker_templates.TEMPLATES["shopify-products"]["columns"]
    ]
    padded = header + ["Extra Field %02d" % i for i in range(30)]
    assert checker.suggest_template(padded) is None


def test_case_whitespace_and_bom_normalized_round_trip():
    header = [
        c["name"] for c in checker_templates.TEMPLATES["klaviyo-list"]["columns"]
    ]
    messy = ["\ufeff" + header[0].upper() + " "] + [h.lower() for h in header[1:]]
    assert checker.suggest_template(messy) == ("klaviyo-list", 10, 10)


def test_suggest_template_has_no_defaults_or_closure():
    fn = checker_suggest.suggest_template
    assert fn.__defaults__ is None
    assert fn.__kwdefaults__ is None
    assert fn.__closure__ is None
    assert fn.__qualname__ == "suggest_template"
