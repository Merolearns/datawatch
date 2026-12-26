"""Track TL pins: contract shape limits and column helpers in
contract_shape.py, re-exported through contract_validation and
engine with identity at every hop."""

import pickle
import subprocess
import sys

import contract_shape
import contract_validation
import engine
import violation_counts

MOVED_CONSTANTS = (
    "TYPES", "MAX_COLUMNS", "MAX_NAME", "MAX_COLUMN_NAME", "MAX_ALLOWED",
    "MAX_ALLOWED_TEXT", "MAX_ALIASES", "MAX_ALIAS_TEXT", "MAX_LIMIT",
    "MAX_FILENAME", "DATE_FORMATS", "SEVERITY_RULES",
)
MOVED_FUNCTIONS = ("column_rule_severity", "shorten")


def test_constants_identity_at_every_hop():
    for name in MOVED_CONSTANTS:
        assert getattr(contract_validation, name) is getattr(contract_shape, name)
        assert getattr(engine, name) is getattr(contract_shape, name)


def test_function_identity_at_every_hop():
    for name in MOVED_FUNCTIONS:
        assert getattr(contract_validation, name) is getattr(contract_shape, name)
        assert getattr(engine, name) is getattr(contract_shape, name)
    assert violation_counts.shorten is contract_shape.shorten


def test_constant_values():
    assert contract_shape.TYPES == frozenset(
        ("string", "integer", "number", "boolean", "date", "email"))
    assert contract_shape.MAX_COLUMNS == 100
    assert contract_shape.MAX_NAME == 120
    assert contract_shape.MAX_COLUMN_NAME == 100
    assert contract_shape.MAX_ALLOWED == 100
    assert contract_shape.MAX_ALLOWED_TEXT == 100_000
    assert contract_shape.MAX_ALIASES == 5
    assert contract_shape.MAX_ALIAS_TEXT == 10_000
    assert contract_shape.MAX_LIMIT == 100
    assert contract_shape.MAX_FILENAME == 255
    assert contract_shape.DATE_FORMATS == frozenset(("iso", "mdy", "dmy"))
    assert contract_shape.SEVERITY_RULES == (
        "required", "type", "range", "pattern", "allowed", "unique", "missing")


def test_module_homes():
    assert contract_shape.column_rule_severity.__module__ == "contract_shape"
    assert contract_shape.shorten.__module__ == "contract_shape"
    assert contract_validation.validate_contract.__module__ == "contract_validation"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import contract_shape; "
        "assert 'contract_validation' not in sys.modules; "
        "assert 'engine' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path_protocol2():
    for fn in (contract_shape.column_rule_severity, contract_shape.shorten):
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def test_old_path_pickle_resolves_through_reexport():
    fn = contract_shape.shorten
    original = fn.__module__
    try:
        fn.__module__ = "contract_validation"
        data = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(data) is contract_validation.shorten


def test_column_rule_severity_round_trips():
    crs = contract_shape.column_rule_severity
    assert crs({}, "type") == "error"
    assert crs({"severity": "warning"}, "type") == "warning"
    assert crs({"severity": "bogus"}, "type") == "error"
    assert crs({"severity_rules": {"type": "warning"}}, "type") == "warning"
    assert crs(
        {"severity": "warning", "severity_rules": {"type": "error"}},
        "type") == "error"
    assert crs({"severity_rules": {"type": "bogus"}}, "type") == "error"
    assert crs({"severity_rules": "nope"}, "type") == "error"
    assert crs({"severity": "warning"}, "missing") == "warning"


def test_shorten_round_trips():
    shorten = contract_shape.shorten
    assert shorten(None) is None
    assert shorten("abc") == "abc"
    assert shorten("x" * 1000) == "x" * 1000
    long_value = shorten("x" * 5000)
    assert len(long_value) == 1000
    assert long_value.endswith(" [truncated]")
    assert shorten("abcdef", 100) == "abcdef"
    assert shorten("abcdef", 5) == " [truncated]"


def test_validate_contract_stays_resident_and_validates():
    validate = contract_validation.validate_contract
    validate({"columns": [{"name": "email", "type": "email", "required": True}]})
    validate({"columns": [{"name": "a", "type": "date", "date_format": "dmy"}]},
             name="Weekly")


def test_validate_contract_refusal_strings_unchanged():
    import pytest

    validate = contract_validation.validate_contract
    cases = [
        ({"columns": "x"}, {}, "A contract can have up to 100 columns."),
        ({"columns": [{"name": "a"}, {"name": "a"}]}, {},
         "Column 'a' is listed twice."),
        ({"columns": [{"name": "a", "type": "blob"}]}, {},
         "Invalid column type for 'a'."),
        ({"columns": [{"name": "a", "date_format": "iso"}]}, {},
         "Date format for 'a' needs a date column."),
        ({"columns": [{"name": "a", "severity": "fatal"}]}, {},
         "Invalid severity for 'a'; use error or warning."),
        ({"columns": [{"name": "a", "required": 1}]}, {},
         "Required and unique must be booleans."),
        ({"columns": [{"name": "a", "aliases": ["a"]}]}, {},
         "Alias 'a' repeats the column name."),
        ({"columns": [{"name": "a", "type": "number", "min": "nan"}]}, {},
         "Min/max must be a finite number."),
    ]
    for contract, kwargs, message in cases:
        with pytest.raises(ValueError) as excinfo:
            validate(contract, **kwargs)
        assert str(excinfo.value) == message
    with pytest.raises(ValueError) as excinfo:
        validate({"columns": []}, name="")
    assert str(excinfo.value) == "Dataset name must be 1 to 120 characters."


def test_patch_on_contract_validation_governs_validate():
    import pytest

    original = contract_validation.MAX_COLUMNS
    contract_validation.MAX_COLUMNS = 1
    try:
        with pytest.raises(ValueError) as excinfo:
            contract_validation.validate_contract(
                {"columns": [{"name": "a"}, {"name": "b"}]})
        assert str(excinfo.value) == "A contract can have up to 1 columns."
    finally:
        contract_validation.MAX_COLUMNS = original


def test_patch_on_leaf_does_not_rebind_resident():
    original = contract_shape.MAX_COLUMNS
    contract_shape.MAX_COLUMNS = 1
    try:
        # The resident bound its own import binding at import time, so
        # validate_contract still applies the contract_validation value.
        contract_validation.validate_contract(
            {"columns": [{"name": "a"}, {"name": "b"}]})
        assert contract_validation.MAX_COLUMNS == 100
    finally:
        contract_shape.MAX_COLUMNS = original
