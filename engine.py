import csv
import datetime
import io
import math
import re
import threading
from collections import Counter
from decimal import Decimal
from functools import wraps

import redos


MAX_TEXT = 5_000_000
MAX_ROWS = 20_000
MAX_SCANNED_ROWS = 25_000
MAX_HEADER = 200
MAX_RAW_WIDTH = 1_000
MAX_COLUMNS = 100
MAX_CELL = 50_000
MAX_CELLS = 500_000
MAX_VIOLATIONS = 5_000
MAX_NAME = 120
MAX_COLUMN_NAME = 100
MAX_ALLOWED = 100
MAX_ALLOWED_VALUE = 200
MAX_ALLOWED_TEXT = 100_000
MAX_LIMIT = 100
MAX_FILENAME = 255
TYPES = frozenset(("string", "integer", "number", "boolean", "date", "email"))

# Shared by authenticated runs and the checker. Never wait while holding a
# request or scheduler thread. Two admitted jobs fit the single worker budget.
_validation_slots = threading.BoundedSemaphore(2)


class ValidationBusy(ValueError):
    pass


def validation_job(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not _validation_slots.acquire(blocking=False):
            raise ValidationBusy("Validation is busy. Try again shortly.")
        try:
            return fn(*args, **kwargs)
        finally:
            _validation_slots.release()

    return wrapped


def shorten(value, limit=1000):
    marker = " [truncated]"
    if value is not None and len(value) > limit:
        return value[:limit - len(marker)] + marker
    return value


def validate_contract(contract, *, name=None, check_patterns=False):
    if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= MAX_NAME):
        raise ValueError(f"Dataset name must be 1 to {MAX_NAME} characters.")
    columns = contract.get("columns", [])
    if not isinstance(columns, list) or len(columns) > MAX_COLUMNS:
        raise ValueError(f"A contract can have up to {MAX_COLUMNS} columns.")
    seen = set()
    allowed_text = 0
    for column in columns:
        if not isinstance(column, dict):
            raise ValueError("Invalid contract column.")
        label = column.get("name")
        if not isinstance(label, str) or not 1 <= len(label) <= MAX_COLUMN_NAME:
            raise ValueError(f"Column names must be 1 to {MAX_COLUMN_NAME} characters.")
        if label in seen:
            raise ValueError(f"Column {label!r} is listed twice.")
        seen.add(label)
        kind = column.get("type", "string")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError(f"Invalid column type for {label!r}.")
        if any(type(column.get(key, False)) is not bool for key in ("required", "unique")):
            raise ValueError("Required and unique must be booleans.")
        allowed = column.get("allowed")
        if allowed is not None:
            if not isinstance(allowed, list) or len(allowed) > MAX_ALLOWED:
                raise ValueError(f"A column can have up to {MAX_ALLOWED} allowed values.")
            for value in allowed:
                if not isinstance(value, str) or len(value) > MAX_ALLOWED_VALUE:
                    raise ValueError(f"Allowed values can have up to {MAX_ALLOWED_VALUE} characters.")
                allowed_text += len(value)
            if allowed_text > MAX_ALLOWED_TEXT:
                raise ValueError(f"Allowed values can have up to {MAX_ALLOWED_TEXT:,} characters per contract.")
        for key in ("min", "max"):
            value = column.get(key)
            if value is None:
                continue
            if type(value) not in (int, float, str):
                raise ValueError("Invalid min/max value.")
            if isinstance(value, int) and value.bit_length() > 333:
                raise ValueError("Min/max value is too large.")
            if len(str(value)) > MAX_LIMIT:
                raise ValueError(f"Min/max values can have up to {MAX_LIMIT} characters.")
            if kind in ("integer", "number") or isinstance(value, (int, float)):
                try:
                    finite = math.isfinite(float(value))
                except (ValueError, OverflowError):
                    finite = False
                if not finite:
                    raise ValueError("Min/max must be a finite number.")
        pattern = column.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str) or len(pattern) > redos.MAX_PATTERN_LENGTH:
                raise ValueError(f"Patterns can have up to {redos.MAX_PATTERN_LENGTH} characters.")
            if pattern and check_patterns:
                try:
                    redos.validate_pattern(pattern)
                except redos.PatternUnsafeError as exc:
                    raise ValueError(f"Pattern for {label!r} is not allowed: {exc}") from exc


def csv_records(text):
    """Yield the header and numbered data records using DictReader semantics."""
    if text is None:
        return
    if len(text) > MAX_TEXT:
        raise ValueError(f"CSV can have up to {MAX_TEXT:,} text characters.")
    if not text.strip():
        return
    width = cells = chars = rows = 0
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    for scanned, raw in enumerate(reader, 1):
        if scanned > MAX_SCANNED_ROWS:
            raise ValueError(f"CSV can have up to {MAX_SCANNED_ROWS:,} scanned rows, including the header and blank rows.")
        if len(raw) > MAX_RAW_WIDTH:
            raise ValueError(f"A raw CSV row can have up to {MAX_RAW_WIDTH:,} fields.")
        for value in raw:
            if len(value) > MAX_CELL:
                raise ValueError(f"A CSV cell can have up to {MAX_CELL:,} characters.")
            chars += len(value)
        if chars > MAX_TEXT:
            raise ValueError(f"CSV can have up to {MAX_TEXT:,} characters of cell text.")
        if scanned == 1:
            width = len(raw)
            if width > MAX_HEADER:
                raise ValueError(f"CSV can have up to {MAX_HEADER} header columns.")
            header = [name.strip() for name in raw]
            if len(set(header)) != width:
                raise ValueError("duplicate column names in CSV header")
            yield header
        elif raw:
            rows += 1
            cells += max(width, len(raw))
            if rows > MAX_ROWS:
                raise ValueError(f"CSV can have up to {MAX_ROWS:,} data rows.")
            if cells > MAX_CELLS:
                raise ValueError(f"CSV can have up to {MAX_CELLS:,} cells, including missing and extra fields.")
            yield raw


def parse_csv_text(text: str) -> list[dict]:
    records = csv_records(text)
    header = next(records, [])
    width = len(header)
    rows = []
    for raw in records:
        row = dict(zip(header, raw))
        for name in header[len(raw):]:
            row[name] = ""
        if len(raw) > width:
            row[None] = raw[width:]
        rows.append(row)
    return rows


def validate_rows(rows, contract):
    present = sum(col["name"] in rows[0] for col in contract.get("columns", [])) if rows else 0
    if len(rows) > MAX_ROWS or len(rows) * present > MAX_CELLS:
        raise ValueError(f"Data exceeds the {MAX_ROWS:,} row or {MAX_CELLS:,} checked cell limit.")
    cells = chars = 0
    for row in rows:
        if len(row) > MAX_HEADER + 1:
            raise ValueError(f"Data can have up to {MAX_HEADER} columns.")
        cells += len(row)
        for key, value in row.items():
            values = value if key is None and isinstance(value, list) else (value,)
            if key is None:
                cells += len(values) - 1
            for item in values:
                if not isinstance(item, str) or len(item) > MAX_CELL:
                    raise ValueError(f"A data cell must be text up to {MAX_CELL:,} characters.")
                chars += len(item)
        if cells > MAX_CELLS or chars > MAX_TEXT:
            raise ValueError("Data exceeds the cell count or cell text limit.")


class ViolationCounts:
    def __init__(self):
        self.retained = []
        self.groups = Counter()
        self.columns = Counter()
        self.bad_rows = set()
        self.total = 0

    def append(self, violation):
        row, column, rule = (violation.get(key) for key in ("row", "column", "rule"))
        self.total += 1
        self.groups[column, rule] += 1
        self.columns[column] += 1
        if row is not None:
            self.bad_rows.add(row)
        if len(self.retained) < MAX_VIOLATIONS:
            violation["message"] = shorten(violation.get("message"))
            violation["value"] = shorten(violation.get("value"))
            self.retained.append(violation)

    def result(self):
        return {
            "violations": self.retained,
            "violations_total": self.total,
            "violations_truncated": self.total > len(self.retained),
            "violations_summary": [
                {"column": column, "rule": rule, "count": count}
                for (column, rule), count in self.groups.most_common()
            ],
            "bad_rows": sorted(self.bad_rows),
        }


def violation_metadata(result):
    """Read exact metadata, with a fallback for pre-migration runs."""
    counts = ViolationCounts()
    for violation in result.get("violations", []):
        counts.append(dict(violation))
    metadata = counts.result()
    metadata.pop("violations")
    if "violations_total" in result:
        metadata["violations_total"] = result["violations_total"]
        metadata["violations_truncated"] = result.get(
            "violations_truncated",
            result["violations_total"] > len(result.get("violations", [])),
        )
        metadata["violations_summary"] = result.get(
            "violations_summary", metadata["violations_summary"]
        )
        metadata["bad_rows"] = result.get("bad_rows", metadata["bad_rows"])
    else:
        metadata["violations_truncated"] = False
    return metadata


def truncation_notice(result):
    return f"Retained {len(result['violations']):,} of {result['violations_total']:,} violations."


def _type_is_valid(value: str, col_type: str) -> bool:
    if col_type == "string":
        return True
    if col_type == "integer":
        return bool(re.fullmatch(r"-?\d+", value))
    if col_type == "number":
        try:
            return math.isfinite(float(value))
        except ValueError:
            return False
    if col_type == "boolean":
        return value.lower() in {"true", "false", "1", "0", "yes", "no"}
    if col_type == "date":
        try:
            datetime.datetime.strptime(value, "%Y-%m-%d")
            return True
        except ValueError:
            return False
    if col_type == "email":
        return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))
    return True


def _comparable(value: str, col_type: str):
    if col_type == "integer":
        return int(value) if len(value) <= 100 else Decimal(value)
    if col_type == "number":
        return float(value)
    return value


def _coerce_limit(limit, col_type: str):
    # Compare numeric limits as floats so an integer min of 0.5 stays 0.5;
    # date limits stay ISO strings (lexicographic order matches date order).
    if col_type in ("integer", "number"):
        return float(limit)
    return str(limit)


def _violation(row, column, rule, message, value):
    return {
        "row": row,
        "column": column,
        "rule": rule,
        "severity": "error",
        "message": message,
        "value": value,
    }


def validate(rows: list[dict[str, str]], contract: dict, *, counts=None) -> dict:
    validate_contract(contract)
    validate_rows(rows, contract)
    violations = counts if counts is not None else ViolationCounts()
    checks_run = 0
    column_stats = {}

    columns = contract.get("columns", [])

    for col in columns:
        name = col.get("name")
        if not name:
            continue
        col_type = col.get("type", "string")
        required = col.get("required", False)
        unique = col.get("unique", False)
        minv = col.get("min")
        maxv = col.get("max")
        pattern = col.get("pattern")
        allowed_values = col.get("allowed") or []
        allowed = set(allowed_values)
        examples = ", ".join(repr(shorten(v, 40)) for v in allowed_values[:3])
        allowed_message = f"{name} must match one of {len(allowed_values)} allowed values ({examples})"

        # Missing column check.
        if not rows or name not in rows[0]:
            checks_run += 1
            violations.append(
                _violation(
                    None,
                    name,
                    "missing_column",
                    f"{name} is missing from the data",
                    None,
                )
            )
            column_stats[name] = {"nulls": 0, "distinct": 0, "violations": 1}
            continue

        seen = {}
        nulls = 0
        distinct_values = set()

        # Compile the user pattern once per column. An invalid pattern is
        # skipped (dataset creation rejects bad patterns; this is defense
        # in depth). An unsafe one raises PatternUnsafeError, which
        # execute_run turns into a blocked dataset instead of running it
        # -- this is what protects datasets stored before the
        # creation-time check existed.
        compiled_pattern = None
        if pattern:
            try:
                compiled_pattern = redos.compile_pattern(pattern)
            except re.error:
                compiled_pattern = None
            except redos.PatternUnsafeError as exc:
                exc.column = name
                exc.pattern = pattern
                raise

        for row_idx, row in enumerate(rows):
            value = row.get(name, "")
            row_num = row_idx + 1

            # Presence / required check.
            checks_run += 1
            if value == "":
                nulls += 1
                if required:
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "required",
                            f"{name} is required but empty",
                            value,
                        )
                    )
                continue

            # Type check.
            checks_run += 1
            if not _type_is_valid(value, col_type):
                violations.append(
                    _violation(
                        row_num,
                        name,
                        "type",
                        f"{name} must be a valid {col_type}",
                        value,
                    )
                )
                continue

            # Range check.
            if col_type in ("integer", "number", "date") and (
                minv is not None or maxv is not None
            ):
                comparable = _comparable(value, col_type)
                if minv is not None:
                    checks_run += 1
                    if comparable < _coerce_limit(minv, col_type):
                        violations.append(
                            _violation(
                                row_num,
                                name,
                                "range",
                                f"{name} must be at least {minv}",
                                value,
                            )
                        )
                if maxv is not None:
                    checks_run += 1
                    if comparable > _coerce_limit(maxv, col_type):
                        violations.append(
                            _violation(
                                row_num,
                                name,
                                "range",
                                f"{name} must be at most {maxv}",
                                value,
                            )
                        )

            # Pattern check (full match, wall-clock guarded). A timeout
            # raises PatternTimeoutError out of validate(); execute_run
            # turns it into a blocked dataset instead of hanging the
            # worker thread.
            if compiled_pattern is not None:
                checks_run += 1
                try:
                    matched = redos.safe_fullmatch(compiled_pattern, value)
                except redos.PatternTimeoutError as exc:
                    exc.column = name
                    exc.pattern = pattern
                    raise
                if not matched:
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "pattern",
                            f"{name} must match pattern {shorten(pattern, 150)!r}",
                            value,
                        )
                    )

            # Allowed values check.
            if allowed:
                checks_run += 1
                if value not in allowed:
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "allowed",
                            allowed_message,
                            value,
                        )
                    )

            # Uniqueness check.
            if unique:
                checks_run += 1
                if value in seen:
                    first_row = seen[value] + 1
                    violations.append(
                        _violation(
                            row_num,
                            name,
                            "unique",
                            (
                                f"{name} must be unique; value "
                                f"first appeared in row {first_row}"
                            ),
                            value,
                        )
                    )
                else:
                    seen[value] = row_idx

            if not unique:
                distinct_values.add(value)

        column_stats[name] = {
            "nulls": nulls,
            "distinct": len(seen if unique else distinct_values),
            "violations": violations.columns[name],
        }

    errors = violations.total
    total_rows = len(rows)

    if total_rows == 0 and columns:
        score = 0.0
    else:
        score = round(100 * (1 - errors / max(1, checks_run)), 1)
        if score < 0:
            score = 0.0

    return {
        "score": score,
        "passed": errors == 0,
        "total_rows": total_rows,
        "checks_run": checks_run,
        **violations.result(),
        "column_stats": column_stats,
        "summary": {"errors": errors, "warnings": 0},
    }
