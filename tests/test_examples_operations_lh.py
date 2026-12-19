"""Track LH pins: operations examples live in examples_operations."""

import subprocess
import sys

import checker
import checker_sanitize
import examples
import examples_operations
import parsers
import public_pages

SLUGS = [
    "monthly-sales-export",
    "payroll-hours",
    "inventory-count",
    "ad-spend-export",
    "bank-transactions",
    "invoice-register",
]


def test_identity_across_modules():
    assert examples._col is examples_operations._col
    assert examples.OPERATIONS_EXAMPLES is examples_operations.OPERATIONS_EXAMPLES
    assert checker.EXAMPLES is examples.EXAMPLES
    for slug, entry in examples_operations.OPERATIONS_EXAMPLES.items():
        assert examples.EXAMPLES[slug] is entry


def test_consumers_and_disjoint_keys():
    assert checker_sanitize.EXAMPLES is examples.EXAMPLES
    assert public_pages.EXAMPLES is examples.EXAMPLES
    leaf_slugs = set(examples_operations.OPERATIONS_EXAMPLES)
    assert leaf_slugs == set(SLUGS[:3])
    assert not leaf_slugs & set(SLUGS[3:])
    assert len(examples.EXAMPLES) == len(leaf_slugs) + 3


def test_leaf_imports_without_resident():
    code = (
        "import sys; import examples_operations; "
        "assert 'examples' not in sys.modules; "
        "assert 'checker' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_col_round_trip():
    plain = examples_operations._col("sku")
    assert plain == {
        "name": "sku",
        "type": "string",
        "required": False,
        "unique": False,
        "min": None,
        "max": None,
        "pattern": None,
        "allowed": None,
    }
    full = examples._col("qty", "integer", required=True, unique=True, min=1)
    assert full["type"] == "integer"
    assert full["required"] is True
    assert full["unique"] is True
    assert full["min"] == 1


def test_merged_gallery_round_trip():
    assert list(examples.EXAMPLES) == SLUGS
    assert list(examples_operations.OPERATIONS_EXAMPLES) == SLUGS[:3]
    sample = examples.EXAMPLES["payroll-hours"]["sample"]
    header, rows, stored, info = parsers.parse_delimited_text(sample)
    assert header[0] == "employee_id"
    assert rows[0]["employee_id"] == "E-101"
    assert examples.EXAMPLES["payroll-hours"]["planted_errors"] == 5
