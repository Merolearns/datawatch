import math
import re
import threading
from collections import Counter
from functools import wraps

import redos

# Track ER engine split: delivery parsers live in parsers.py;
# re-exported here so every existing caller is unchanged. Parser
# caps have one source of truth in parsers; engine body reads them
# through the parsers module so both halves always agree.
import parsers
from parsers import (  # noqa: F401
    DELIMITERS,
    JSON_CONTENT_TYPES,
    JSON_PARSE_DEADLINE,
    JSON_PRECHECK_MIN_BYTES,
    JSON_SEGMENT_TRIGGER,
    MAX_CELL,
    MAX_CELLS,
    MAX_HEADER,
    MAX_RAW_WIDTH,
    MAX_ROWS,
    MAX_SCANNED_ROWS,
    MAX_TEXT,
    XLSX_CONTENT_TYPE,
    XLSX_MAX_ENTRIES,
    XLSX_MAX_UNCOMPRESSED,
    XLSX_PARSE_DEADLINE,
    _DECIMAL_COMMA,
    _JSON_TOKEN_RE,
    _PLAIN_NUMBER,
    _json_constant,
    _json_exact_key_scan,
    _json_key_precheck,
    _json_object,
    _json_text,
    check_xlsx_zip,
    content_hash,
    csv_records,
    decimal_comma_columns,
    decode_text_bytes,
    is_xlsx_bytes,
    json_cell_text,
    normalize_decimal_commas,
    parse_csv_text,
    parse_delimited_text,
    parse_json_bytes,
    parse_xlsx_bytes,
    resolve_columns,
    sniff_delimiter,
    sniff_json_kind,
    table_to_csv_text,
    xlsx_cell_text,
    xlsx_sheet,
)


# Track ES engine split: cross-field and aggregate rules live in
# cross_rules.py; re-exported here so every existing caller is
# unchanged. Constants have one source of truth in cross_rules.
import cross_rules  # noqa: F401
import primitives  # noqa: F401
from primitives import (  # noqa: F401
    _ISO_DATE,
    _SLASH_DATE,
    _comparable,
    _decimal,
    _decimal_sum,
    _exact_decimal,
    _semantic_number,
    _show_decimal,
    _show_rule_number,
    _violation,
    parse_date,
    type_is_valid,
)
from cross_rules import (  # noqa: F401
    COMPARE_OPS,
    CROSS_RULE_KINDS,
    FILTERABLE_KINDS,
    GROUP_KINDS,
    MAX_AGGREGATE_VALUE,
    MAX_ALLOWED_VALUE,
    MAX_CROSS_RULES,
    MAX_EXPECTED_GROUPS,
    MAX_EXPECTED_LISTS,
    MAX_EXPECTED_LIST_NAME,
    MAX_FILTER_VALUES,
    MAX_TOLERANCE,
    SEVERITIES,
    _RuleViolations,
    _band_words,
    _column_total,
    _describe_cross_rule,
    _edit_distance,
    _evaluate_aggregate_rule,
    _evaluate_cross_rules,
    _evaluate_group_rule,
    _excluded_note,
    _expected_group_failures,
    _expected_group_words,
    _filter_note,
    _filter_words,
    _filtered_rows,
    _group_rows,
    _normalize_group_name,
    _report_group_failures,
    _require_numeric,
    _semantic_cross_rule,
    _summary_groups,
    _validate_aggregate_value,
    _validate_band,
    _validate_cross_rules,
    _validate_expected_groups,
    _validate_expected_lists,
    _validate_filter,
    _validate_tolerance,
    _zero_filter_failure,
    cross_rule_columns,
    cross_rule_fingerprint,
    describe_cross_rule,
    expected_group_renames,
    expected_group_values,
    group_names_look_alike,
    group_values_problem,
    materialize_expected_list,
    pair_group_renames,
)

TYPES = frozenset(("string", "integer", "number", "boolean", "date", "email"))
MAX_COLUMNS = 100
MAX_VIOLATIONS = 5_000
MAX_NAME = 120
MAX_COLUMN_NAME = 100
MAX_ALLOWED = 100
MAX_ALLOWED_TEXT = 100_000
# Header aliases: alternate names a client may send for one contract
# column (Email Address becomes email). Matching is exact and
# case-sensitive, like contract column names themselves; headers are
# stripped of surrounding whitespace at parse time on every path.
MAX_ALIASES = 5
MAX_ALIAS_TEXT = 10_000
MAX_LIMIT = 100
MAX_FILENAME = 255
# Contract-declared date order for slash dates. Undeclared slash dates
# are accepted only when one part is over 12, so the order is provable;
# an ambiguous value such as 03/04/2026 is flagged, never guessed.
DATE_FORMATS = frozenset(("iso", "mdy", "dmy"))
# Per-column severity: "error" (default) fails the delivery; "warning"
# is reported and counted separately, never fails the delivery, never
# puts a row in the bad-rows export, and weighs a quarter of an error
# in the score (see validate). Structural problems that make the file
# ambiguous (alias conflicts) stay errors regardless of column severity.
WARNING_SCORE_WEIGHT = 0.25
# Per-rule severity overrides live under a column's "severity_rules"
# map, omitted when empty so existing contracts keep their exact
# shape. Keys name the rule kinds a column check can break; "missing"
# is the missing-column check (violation rule "missing_column").
# Alias conflicts are structural and always errors, so they have no
# override. Cross-field rules carry their own "severity", stored
# only when warning.
SEVERITY_RULES = (
    "required", "type", "range", "pattern", "allowed", "unique", "missing",
)


def column_rule_severity(column, rule):
    """Effective severity of one column rule: the per-rule override
    when set, else the column severity, else error."""
    overrides = column.get("severity_rules")
    if isinstance(overrides, dict):
        override = overrides.get(rule)
        if override in SEVERITIES:
            return override
    severity = column.get("severity")
    return severity if severity in SEVERITIES else "error"

# Cross-field rules: contract-level checks between columns of one row
# (due date on or after issue date, clicks not over impressions,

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
    claimed = {}  # header name -> contract column that claims it
    allowed_text = 0
    alias_text = 0
    for column in columns:
        if not isinstance(column, dict):
            raise ValueError("Invalid contract column.")
        label = column.get("name")
        if not isinstance(label, str) or not 1 <= len(label) <= MAX_COLUMN_NAME:
            raise ValueError(f"Column names must be 1 to {MAX_COLUMN_NAME} characters.")
        if label in seen:
            raise ValueError(f"Column {label!r} is listed twice.")
        seen.add(label)
        if label in claimed:
            raise ValueError(
                f"Column {label!r} is already an alias of "
                f"{claimed[label]!r}; one header cannot feed two columns."
            )
        claimed[label] = label
        aliases = column.get("aliases")
        if aliases is not None:
            if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES:
                raise ValueError(
                    f"A column can have up to {MAX_ALIASES} header aliases."
                )
            for alias in aliases:
                if (
                    not isinstance(alias, str)
                    or not 1 <= len(alias) <= MAX_COLUMN_NAME
                    or alias != alias.strip()
                ):
                    raise ValueError(
                        f"Header aliases must be 1 to {MAX_COLUMN_NAME} "
                        "characters with no surrounding whitespace."
                    )
                alias_text += len(alias)
                if alias_text > MAX_ALIAS_TEXT:
                    raise ValueError(
                        f"Header aliases can have up to "
                        f"{MAX_ALIAS_TEXT:,} characters per contract."
                    )
                if alias == label:
                    raise ValueError(
                        f"Alias {alias!r} repeats the column name."
                    )
                if alias in claimed:
                    raise ValueError(
                        f"Alias {alias!r} for {label!r} is already "
                        f"claimed by {claimed[alias]!r}; one header "
                        "cannot feed two columns."
                    )
                claimed[alias] = label
        kind = column.get("type", "string")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError(f"Invalid column type for {label!r}.")
        date_format = column.get("date_format")
        if date_format is not None:
            if date_format not in DATE_FORMATS:
                raise ValueError(
                    f"Invalid date format for {label!r}; use iso, mdy, or dmy."
                )
            if kind != "date":
                raise ValueError(
                    f"Date format for {label!r} needs a date column."
                )
        severity = column.get("severity")
        if severity is not None and severity not in SEVERITIES:
            raise ValueError(
                f"Invalid severity for {label!r}; use error or warning."
            )
        severity_rules = column.get("severity_rules")
        if severity_rules is not None:
            if not isinstance(severity_rules, dict):
                raise ValueError(
                    f"Per-rule severity for {label!r} must be a map "
                    "of rule kind to error or warning."
                )
            for rule_kind, rule_severity in severity_rules.items():
                if rule_kind not in SEVERITY_RULES:
                    raise ValueError(
                        f"Unknown rule kind {rule_kind!r} in per-rule "
                        f"severity for {label!r}; use one of "
                        f"{', '.join(SEVERITY_RULES)}."
                    )
                if rule_severity not in SEVERITIES:
                    raise ValueError(
                        f"Invalid {rule_kind} severity for {label!r}; "
                        "use error or warning."
                    )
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
    _validate_expected_lists(contract)
    _validate_cross_rules(contract, columns)


def _semantic_column(column):
    """One column with explicit defaults dropped and unordered
    lists sorted, so two spellings of the same checks compare
    equal. Column order itself stays significant."""
    if not isinstance(column, dict):
        return column
    result = {}
    for key, value in column.items():
        if key == "type" and value == "string":
            continue
        if key in ("required", "unique") and value is False:
            continue
        if key in (
            "min", "max", "pattern", "allowed", "aliases",
            "date_format",
        ) and value is None:
            continue
        if key == "severity" and value == "error":
            continue
        if key == "allowed" and isinstance(value, list):
            value = sorted(set(value))
            if not value:
                continue
        if key == "aliases" and isinstance(value, list) and not value:
            continue
        if key in ("min", "max") and column.get("type") in (
            "integer", "number",
        ):
            value = _semantic_number(value)
        result[key] = value
    overrides = result.get("severity_rules")
    if isinstance(overrides, dict):
        base = column.get("severity")
        base = base if base in SEVERITIES else "error"
        overrides = {
            kind: severity
            for kind, severity in overrides.items()
            if severity != base
        }
        if overrides:
            result["severity_rules"] = overrides
        else:
            result.pop("severity_rules", None)
    return result


def contracts_semantically_equal(first, second):
    """True when two contracts check exactly the same things,
    even if spelled differently: allowed-list order, alias order,
    filter and expected-group order, and explicit-versus-omitted
    defaults do not count as changes. Used by the no-op save
    guard so a cosmetic edit creates no version and reactivates
    no warning acknowledgements."""
    def normalized(contract):
        if not isinstance(contract, dict):
            return contract
        result = {}
        for key, value in contract.items():
            if key == "columns":
                value = [
                    _semantic_column(column)
                    for column in (value or [])
                ]
            elif key == "cross_rules":
                value = [
                    _semantic_cross_rule(rule)
                    for rule in (value or [])
                ]
                if not value:
                    continue
            result[key] = value
        result.setdefault("columns", [])
        return result

    return normalized(first) == normalized(second)





def run_diff(current, previous):
    """What changed versus the previous completed run of the same dataset.

    Computed from stored exact aggregates only (score, row count, exact
    violation totals and per-column/rule counts), never from the capped
    violation list, so truncation cannot skew it. Returns None when there
    is no previous run to compare against.
    """
    if not previous:
        return None
    now_groups = _summary_groups(current)
    before_groups = _summary_groups(previous)
    def type_entry(key, count):
        column, rule, severity = key
        return {
            "column": column,
            "rule": rule,
            "severity": severity,
            "count": count,
        }

    new_types = [
        type_entry(key, count)
        for key, count in now_groups.items()
        if key not in before_groups
    ]
    resolved_types = [
        type_entry(key, count)
        for key, count in before_groups.items()
        if key not in now_groups
    ]
    new_types.sort(key=lambda item: (-item["count"], item["column"] or "", item["rule"]))
    resolved_types.sort(
        key=lambda item: (-item["count"], item["column"] or "", item["rule"])
    )
    now_columns = Counter()
    for (column, _rule, _severity), count in now_groups.items():
        now_columns[column] += count
    before_columns = Counter()
    for (column, _rule, _severity), count in before_groups.items():
        before_columns[column] += count
    column_changes = [
        {
            "column": column,
            "before": before_columns.get(column, 0),
            "after": now_columns.get(column, 0),
            "delta": now_columns.get(column, 0) - before_columns.get(column, 0),
        }
        for column in set(now_columns) | set(before_columns)
    ]
    column_changes = [change for change in column_changes if change["delta"]]
    column_changes.sort(
        key=lambda change: (-abs(change["delta"]), change["column"] or "")
    )
    return {
        "previous_run_id": previous.get("id"),
        "previous_created_at": previous.get("created_at"),
        "score_delta": round(current["score"] - previous["score"], 1),
        "total_rows_delta": current["total_rows"] - previous["total_rows"],
        "violations_total_delta": (
            current["violations_total"] - previous["violations_total"]
        ),
        "new_violation_types": new_types,
        "resolved_violation_types": resolved_types,
        "column_changes": column_changes[:5],
    }


def validate_rows(rows, contract, present=None):
    if present is None:
        present = sum(col["name"] in rows[0] for col in contract.get("columns", [])) if rows else 0
    if len(rows) > parsers.MAX_ROWS or len(rows) * present > parsers.MAX_CELLS:
        raise ValueError(f"Data exceeds the {parsers.MAX_ROWS:,} row or {parsers.MAX_CELLS:,} checked cell limit.")
    cells = chars = 0
    for row in rows:
        if len(row) > parsers.MAX_HEADER + 1:
            raise ValueError(f"Data can have up to {parsers.MAX_HEADER} columns.")
        cells += len(row)
        for key, value in row.items():
            values = value if key is None and isinstance(value, list) else (value,)
            if key is None:
                cells += len(values) - 1
            for item in values:
                if not isinstance(item, str) or len(item) > parsers.MAX_CELL:
                    raise ValueError(f"A data cell must be text up to {parsers.MAX_CELL:,} characters.")
                chars += len(item)
        if cells > parsers.MAX_CELLS or chars > parsers.MAX_TEXT:
            raise ValueError("Data exceeds the cell count or cell text limit.")


class ViolationCounts:
    """Exact violation aggregates, split by severity.

    Errors and warnings are counted separately. Only error rows are
    bad rows; a row whose only problems are warnings stays in the
    clean export and is listed under warning_rows instead.
    Acknowledged warnings (the owner has accepted that warning group
    for now) are still listed and grouped, marked acknowledged, but
    they are not part of the warnings count that drives badges,
    alerts, digest totals, or the score: they weigh zero. The
    acknowledged count is reported separately so the exclusion is
    always disclosed next to the numbers it affects.
    """

    def __init__(self, acknowledged=None):
        # Optional matcher (column, rule, value, group, group_by)
        # -> bool marking
        # warning violations the owner has acknowledged.
        self._acknowledged_matcher = acknowledged
        self._retained_errors = []
        self._retained_warnings = []
        self._retained_acknowledged = []
        self.groups = Counter()
        self.columns = Counter()
        self.column_warnings = Counter()
        self.column_acknowledged = Counter()
        self.bad_rows = set()
        self.warning_row_counts = Counter()
        self.acknowledged_row_counts = Counter()
        self.total = 0
        self.errors = 0
        self.warnings = 0
        self.acknowledged_warnings = 0

    def append(self, violation):
        row, column, rule = (violation.get(key) for key in ("row", "column", "rule"))
        severity = violation.get("severity")
        if severity not in SEVERITIES:
            severity = "error"
            violation["severity"] = severity
        acknowledged = severity == "warning" and (
            bool(violation.get("acknowledged"))
            or (
                self._acknowledged_matcher is not None
                and self._acknowledged_matcher(
                    column, rule, violation.get("value"),
                    violation.get("group"),
                    violation.get("group_by"),
                    violation.get("rule_fingerprint"),
                    violation.get("deviation"),
                    row,
                    violation.get("expected"),
                )
            )
        )
        if acknowledged:
            violation["acknowledged"] = True
        else:
            violation.pop("acknowledged", None)
        self.total += 1
        self.groups[
            column, rule, severity, acknowledged,
            violation.get("group"), violation.get("group_by"),
        ] += 1
        self.columns[column] += 1
        if acknowledged:
            self.acknowledged_warnings += 1
            self.column_acknowledged[column] += 1
            if row is not None:
                self.acknowledged_row_counts[row] += 1
        elif severity == "warning":
            self.warnings += 1
            self.column_warnings[column] += 1
            if row is not None:
                self.warning_row_counts[row] += 1
        else:
            self.errors += 1
            if row is not None:
                self.bad_rows.add(row)
        retained = (
            self._retained_acknowledged
            if acknowledged
            else self._retained_warnings
            if severity == "warning"
            else self._retained_errors
        )
        if len(retained) < MAX_VIOLATIONS:
            violation["message"] = shorten(violation.get("message"))
            violation["value"] = shorten(violation.get("value"))
            retained.append(violation)

    def reallocate_acknowledged(self, demoted, promoted):
        """Move aggregate-cap credit between acknowledgements.

        The matcher streams in validation order, so the aggregate
        cap first credits whoever validates first. Finalize
        reassigns credit fairly (reviewed volume reserved,
        headroom shared by growth); this moves the exact counts,
        groups, row lists, and retained flags to match. Keys are
        (column, rule, group, group_by, row).
        """
        def move(key, was_acknowledged):
            column, rule, group, group_by, row = key
            old = (column, rule, "warning", was_acknowledged,
                   group, group_by)
            new = (column, rule, "warning", not was_acknowledged,
                   group, group_by)
            self.groups[old] -= 1
            if self.groups[old] <= 0:
                del self.groups[old]
            self.groups[new] += 1
            if was_acknowledged:
                self.acknowledged_warnings -= 1
                self.warnings += 1
                self.column_acknowledged[column] -= 1
                self.column_warnings[column] += 1
                if row is not None:
                    self.acknowledged_row_counts[row] -= 1
                    self.warning_row_counts[row] += 1
                bucket = self._retained_acknowledged
            else:
                self.warnings -= 1
                self.acknowledged_warnings += 1
                self.column_warnings[column] -= 1
                self.column_acknowledged[column] += 1
                if row is not None:
                    self.warning_row_counts[row] -= 1
                    self.acknowledged_row_counts[row] += 1
                bucket = self._retained_warnings
            for violation in bucket:
                if (
                    violation.get("column") == column
                    and violation.get("rule") == rule
                    and violation.get("group") == group
                    and violation.get("group_by") == group_by
                    and violation.get("row") == row
                    and bool(violation.get("acknowledged"))
                    == was_acknowledged
                ):
                    if was_acknowledged:
                        violation.pop("acknowledged", None)
                    else:
                        violation["acknowledged"] = True
                    break

        for key in demoted:
            move(key, True)
        for key in promoted:
            move(key, False)

    @property
    def retained(self):
        # Priority when the shared cap binds: errors first, then
        # unacknowledged warnings, then acknowledged warnings, so
        # neither a warning flood nor an acknowledged group can
        # hide actionable violations from the stored list, the run
        # page, or exports. Counts and groups are full-scan exact
        # regardless of what is retained.
        merged = self._retained_errors[:MAX_VIOLATIONS]
        merged += self._retained_warnings[: MAX_VIOLATIONS - len(merged)]
        merged += self._retained_acknowledged[
            : MAX_VIOLATIONS - len(merged)
        ]
        return merged

    def result(self):
        retained = self.retained
        return {
            "violations": retained,
            "violations_total": self.total,
            "violations_truncated": self.total > len(retained),
            "violations_summary": [
                {
                    "column": column,
                    "rule": rule,
                    "severity": severity,
                    "count": count,
                    **({"acknowledged": True} if acknowledged else {}),
                    **(
                        {"group": group, "group_by": group_by}
                        if group is not None else {}
                    ),
                }
                for (
                    column, rule, severity, acknowledged,
                    group, group_by,
                ), count in self.groups.most_common()
            ],
            "bad_rows": sorted(self.bad_rows),
            "warning_rows": sorted(
                row for row, count
                in self.warning_row_counts.items() if count > 0
            ),
            "acknowledged_warning_rows": sorted(
                row for row, count
                in self.acknowledged_row_counts.items() if count > 0
            ),
        }


def violation_metadata(result):
    """Read exact metadata, with a fallback for pre-migration runs."""
    counts = ViolationCounts()
    for violation in result.get("violations", []):
        counts.append(dict(violation))
    metadata = counts.result()
    metadata.pop("violations")
    metadata["cross_skipped"] = result.get("cross_skipped", 0)
    metadata["cross_filtered"] = result.get("cross_filtered", 0)
    metadata["acknowledgement_excess_warnings"] = result.get(
        "acknowledgement_excess_warnings", 0
    )
    metadata["acknowledgement_excess_detail"] = result.get(
        "acknowledgement_excess_detail", []
    )
    precedence, guards = guard_reason_totals(
        metadata["acknowledgement_excess_detail"]
    )
    metadata["acknowledgement_excess_reasons"] = result.get(
        "acknowledgement_excess_reasons", precedence
    )
    metadata["acknowledgement_guard_reasons"] = result.get(
        "acknowledgement_guard_reasons", guards
    )
    metadata["acknowledgement_refill_credited"] = result.get(
        "acknowledgement_refill_credited", 0
    )
    metadata["acknowledgement_aggregate_excess_warnings"] = (
        result.get("acknowledgement_aggregate_excess_warnings", 0)
    )
    metadata["acknowledgement_deviation_excess_warnings"] = (
        result.get("acknowledgement_deviation_excess_warnings", 0)
    )
    metadata["acknowledgement_aggregate_cap"] = result.get(
        "acknowledgement_aggregate_cap"
    )
    metadata[
        "acknowledgement_aggregate_deviation_excess_warnings"
    ] = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    metadata["acknowledgement_aggregate_deviation_cap"] = (
        result.get("acknowledgement_aggregate_deviation_cap")
    )
    metadata["acknowledgement_provisional_excess_warnings"] = (
        result.get(
            "acknowledgement_provisional_excess_warnings", 0
        )
    )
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
        metadata["warning_rows"] = result.get(
            "warning_rows", metadata["warning_rows"]
        )
        metadata["acknowledged_warning_rows"] = result.get(
            "acknowledged_warning_rows",
            metadata["acknowledged_warning_rows"],
        )
    else:
        metadata["violations_truncated"] = False
    return metadata


def truncation_notice(result):
    return f"Retained {len(result['violations']):,} of {result['violations_total']:,} violations."




def _coerce_limit(limit, col_type: str, date_format=None):
    # Compare numeric limits as floats so an integer min of 0.5 stays 0.5;
    # date limits normalize to ISO strings (lexicographic order matches
    # date order), accepting the same formats as delivered values.
    if col_type in ("integer", "number"):
        return float(limit)
    if col_type == "date":
        parsed, _ambiguous = parse_date(str(limit), date_format)
        return parsed.isoformat() if parsed else str(limit)
    return str(limit)


def value_satisfies_column(column, value):
    """True when value passes the column rules other than allowed.

    Used before adding a value to an allowed list, so the contract
    never both allows and forbids the same value through its type,
    range, or pattern rules.
    """
    col_type = column.get("type", "string")
    date_format = column.get("date_format")
    if not type_is_valid(value, col_type, date_format):
        return False
    if col_type in ("integer", "number", "date"):
        comparable = _comparable(value, col_type, date_format)
        minv, maxv = column.get("min"), column.get("max")
        if minv is not None and comparable < _coerce_limit(
            minv, col_type, date_format
        ):
            return False
        if maxv is not None and comparable > _coerce_limit(
            maxv, col_type, date_format
        ):
            return False
    pattern = column.get("pattern")
    if pattern:
        try:
            compiled = redos.compile_pattern(pattern)
            if not redos.safe_fullmatch(compiled, value):
                return False
        except (re.error, redos.PatternUnsafeError, redos.PatternTimeoutError):
            return False
    return True


GUARD_REASON_ORDER = (
    "ceiling",
    "deviation",
    "aggregate_cap",
    "aggregate_deviation_cap",
)
GUARD_REASON_LABELS = {
    "ceiling": "the ceiling",
    "deviation": "the deviation bound",
    "aggregate_cap": "the dataset aggregate cap",
    "aggregate_deviation_cap": (
        "the dataset aggregate deviation cap"
    ),
}


def guard_reason_totals(detail):
    """Aggregate (precedence, guard) reason counts across the
    per-acknowledgement excess detail. Precedence counts each
    excess warning once, under the first guard that fired;
    guard counts every guard that demonstrably fired, so one
    warning can appear under more than one guard and the guard
    counts do not add up to the excess total. Counts only:
    no acknowledged values or group names, so the totals are
    safe for alerts, share pages, and the digest."""
    precedence = {}
    guards = {}
    for item in detail or []:
        for reason, count in (item.get("reasons") or {}).items():
            if count:
                precedence[reason] = (
                    precedence.get(reason, 0) + count
                )
        for reason, count in (
            item.get("guard_reasons") or {}
        ).items():
            if count:
                guards[reason] = guards.get(reason, 0) + count
    ordered = [
        reason for reason in GUARD_REASON_ORDER
        if reason in precedence or reason in guards
    ] + sorted(
        (set(precedence) | set(guards))
        - set(GUARD_REASON_ORDER)
    )
    return (
        {reason: precedence[reason] for reason in ordered
         if reason in precedence},
        {reason: guards[reason] for reason in ordered
         if reason in guards},
    )


def guard_disclosure(detail):
    """One plain sentence naming every guard that fired on
    excess warnings, or None when the guard counts match the
    precedence counts already disclosed (nothing was hidden
    behind another guard). Non-additive wording is explicit
    because one warning can sit under several guards."""
    precedence, guards = guard_reason_totals(detail)
    if not guards or guards == precedence:
        return None
    parts = ", ".join(
        f"{count} past {GUARD_REASON_LABELS.get(reason, reason)}"
        for reason, count in guards.items()
    )
    total = sum(precedence.values())
    return (
        f"The {total} excess warning"
        f"{'s are' if total != 1 else ' is'} counted once "
        "each in the totals above. Counting every "
        "acknowledgement guard that fired, including ones "
        "hidden behind another (one warning can appear "
        "under more than one guard, so these counts do "
        f"not add up): {parts}."
    )


def _excess_detail(matcher):
    """Per-acknowledgement excess breakdown from a matcher, or []
    when the matcher carries no tallies."""
    excess_by_ack = getattr(matcher, "excess_by_ack", None)
    ack_info = getattr(matcher, "ack_info", None)
    if not excess_by_ack or not ack_info:
        return []
    detail = []
    for ack_id, excess in excess_by_ack.items():
        info = ack_info.get(ack_id, {})
        detail.append(
            {
                "acknowledgement_id": ack_id,
                "column": info.get("column"),
                "rule": info.get("rule"),
                "value": info.get("value"),
                "group": info.get("group"),
                "group_by": info.get("group_by"),
                "ceiling": info.get("ceiling"),
                "matched": info.get("matched"),
                "excess": excess,
                "reasons": info.get("excess_reasons", {}),
                "guard_reasons": info.get("guard_reasons", {}),
                "deviation_bound": info.get("deviation_bound"),
                "provisional": bool(info.get("provisional")),
            }
        )
    detail.sort(key=lambda item: -item["excess"])
    return detail


def validate(
    rows: list[dict[str, str]], contract: dict, *, counts=None,
    acknowledged=None, group_aliases=None,
) -> dict:
    """Validate rows against a contract.

    acknowledged, when given, is a matcher (column, rule, value)
    marking warning violations the owner has accepted for now:
    they stay listed, marked acknowledged, but weigh zero in the
    score and stay out of the warnings count (see ViolationCounts).
    It applies only when counts is not supplied by the caller. A
    matcher may carry an excess tally (matches past an
    acknowledgement growth ceiling); it is reported as
    acknowledgement_excess_warnings so the growth is disclosed
    next to the counts it rejoined. group_aliases carries active
    rename transitions ({list_name, rule_index, group_by, old,
    new}): either name satisfies expected-group presence while
    the transition runs.
    """
    validate_contract(contract)
    header = [key for key in rows[0] if key is not None] if rows else []
    resolved, conflicts = resolve_columns(header, contract)
    validate_rows(
        rows, contract, present=sum(1 for arrived in resolved.values() if arrived)
    )
    violations = (
        counts if counts is not None else ViolationCounts(acknowledged)
    )
    checks_run = 0
    column_stats = {}

    columns = contract.get("columns", [])

    # A canonical name and its alias (or two aliases) in one file is
    # ambiguous: which column feeds the contract? Report it as an
    # error and check values under the canonical name (resolve_columns
    # already picked it), so the rest of the run stays meaningful.
    for name, arrived_names in conflicts:
        checks_run += 1
        violations.append(
            _violation(
                None,
                name,
                "alias_conflict",
                f"{name} arrived under more than one header "
                f"({', '.join(arrived_names)}); send only one of them",
                None,
            )
        )

    for col in columns:
        name = col.get("name")
        if not name:
            continue
        col_type = col.get("type", "string")
        # Effective severity per rule kind: a per-rule override in
        # severity_rules wins over the column severity.
        severity = {
            rule: column_rule_severity(col, rule)
            for rule in SEVERITY_RULES
        }
        required = col.get("required", False)
        unique = col.get("unique", False)
        minv = col.get("min")
        maxv = col.get("max")
        pattern = col.get("pattern")
        date_format = col.get("date_format")
        allowed_values = col.get("allowed") or []
        allowed = set(allowed_values)
        examples = ", ".join(repr(shorten(v, 40)) for v in allowed_values[:3])
        allowed_message = f"{name} must match one of {len(allowed_values)} allowed values ({examples})"

        # Missing column check. The column may arrive under an alias.
        arrived = resolved.get(name)
        if not rows or arrived is None:
            checks_run += 1
            violations.append(
                _violation(
                    None,
                    name,
                    "missing_column",
                    f"{name} is missing from the data",
                    None,
                    severity["missing"],
                )
            )
            column_stats[name] = {
                "nulls": 0,
                "distinct": 0,
                "violations": 1,
                "warnings": (
                    1
                    if severity["missing"] == "warning"
                    and not violations.column_acknowledged[name]
                    else 0
                ),
            }
            if violations.column_acknowledged[name]:
                column_stats[name]["acknowledged_warnings"] = (
                    violations.column_acknowledged[name]
                )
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
            value = row.get(arrived, "")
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
                            severity["required"],
                        )
                    )
                continue

            # Type check.
            checks_run += 1
            if not type_is_valid(value, col_type, date_format):
                if col_type == "date" and parse_date(value, date_format)[1]:
                    message = (
                        f"{name} date {value!r} is ambiguous "
                        "(month/day or day/month); use YYYY-MM-DD or "
                        "declare the column date format"
                    )
                else:
                    message = f"{name} must be a valid {col_type}"
                violations.append(
                    _violation(
                        row_num, name, "type", message, value,
                        severity["type"],
                    )
                )
                continue

            # Range check.
            if col_type in ("integer", "number", "date") and (
                minv is not None or maxv is not None
            ):
                comparable = _comparable(value, col_type, date_format)
                if minv is not None:
                    checks_run += 1
                    if comparable < _coerce_limit(minv, col_type, date_format):
                        violations.append(
                            _violation(
                                row_num,
                                name,
                                "range",
                                f"{name} must be at least {minv}",
                                value,
                                severity["range"],
                            )
                        )
                if maxv is not None:
                    checks_run += 1
                    if comparable > _coerce_limit(maxv, col_type, date_format):
                        violations.append(
                            _violation(
                                row_num,
                                name,
                                "range",
                                f"{name} must be at most {maxv}",
                                value,
                                severity["range"],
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
                            severity["pattern"],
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
                            severity["allowed"],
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
                            severity["unique"],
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
            "warnings": violations.column_warnings[name],
        }
        if violations.column_acknowledged[name]:
            column_stats[name]["acknowledged_warnings"] = (
                violations.column_acknowledged[name]
            )

    errors_before_cross = violations.errors
    warnings_before_cross = violations.warnings
    acknowledged_before_cross = violations.acknowledged_warnings
    cross_checks, cross_skipped, cross_filtered = _evaluate_cross_rules(
        rows, contract, resolved, violations,
        group_aliases=group_aliases,
    )
    checks_run += cross_checks
    finalize = getattr(
        violations._acknowledged_matcher, "finalize", None
    )
    if finalize is not None:
        demoted, promoted = finalize()
        if demoted or promoted:
            violations.reallocate_acknowledged(demoted, promoted)
    for name, stats in column_stats.items():
        stats["violations"] = violations.columns[name]
        stats["warnings"] = violations.column_warnings[name]
        if violations.column_acknowledged[name]:
            stats["acknowledged_warnings"] = (
                violations.column_acknowledged[name]
            )
        else:
            stats.pop("acknowledged_warnings", None)

    errors = violations.errors
    warnings = violations.warnings
    acknowledged_warnings = violations.acknowledged_warnings
    total_rows = len(rows)

    # Score: 100 * (1 - (errors + 0.25 * warnings) / checks_run),
    # floored at 0. A warning weighs a quarter of an error, so a
    # warn-only delivery still scores below 100 but never fails:
    # passed means zero errors, with or without warnings.
    # Acknowledged warnings weigh zero, are not in warnings, and
    # their checks leave the denominator too, so acknowledged
    # volume can never dilute the penalty from actionable
    # violations.
    if total_rows == 0 and columns:
        score = 0.0
    else:
        weighted = errors + WARNING_SCORE_WEIGHT * warnings
        denominator = max(1, checks_run - acknowledged_warnings)
        score = round(100 * (1 - weighted / denominator), 1)
        if score < 0:
            score = 0.0

    return {
        "score": score,
        "passed": errors == 0,
        "passed_with_warnings": errors == 0 and warnings > 0,
        "total_rows": total_rows,
        "checks_run": checks_run,
        # Cross-field share of the denominator, so a score change
        # after adding rules can be read honestly.
        "cross_checks_run": cross_checks,
        "cross_errors": errors - errors_before_cross,
        # Operand cells excluded from aggregate sums (blank or
        # type-invalid), counted per rule. Disclosed, never silent.
        "cross_skipped": cross_skipped,
        # Rows excluded by aggregate rule filters, counted per
        # rule. Chosen exclusions, disclosed separately from the
        # blank or invalid cells in cross_skipped.
        "cross_filtered": cross_filtered,
        "cross_warnings": warnings - warnings_before_cross,
        "cross_acknowledged_warnings": (
            acknowledged_warnings - acknowledged_before_cross
        ),
        "acknowledged_warnings": acknowledged_warnings,
        # Warnings that matched an acknowledgement group but grew
        # past its ceiling: counted in warnings above, disclosed
        # here so the excess is never silent.
        "acknowledgement_excess_warnings": getattr(
            acknowledged, "excess", 0
        ) if counts is None else 0,
        # Which acknowledgement each excess warning belonged to, so
        # the run page can name the group, its ceiling, and the
        # reconciliation instead of a bare total.
        "acknowledgement_excess_detail": _excess_detail(acknowledged)
        if counts is None else [],
        # Guard totals across the detail: precedence counts
        # each excess warning once; guard counts every guard
        # that fired and do not add up (see guard_reason_totals).
        "acknowledgement_excess_reasons": guard_reason_totals(
            _excess_detail(acknowledged)
        )[0] if counts is None else {},
        "acknowledgement_guard_reasons": guard_reason_totals(
            _excess_detail(acknowledged)
        )[1] if counts is None else {},
        # Acknowledgements given freed aggregate-cap credit
        # under the least-recently-credited rotation, so the
        # run page can say rotation happened.
        "acknowledgement_refill_credited": len(
            getattr(acknowledged, "refill_credited", [])
        ) if counts is None else 0,
        # Subsets of the excess above, by guard: warnings held
        # back by the dataset aggregate cap, and numeric
        # aggregate warnings whose deviation outgrew the bound
        # the owner acknowledged. The cap that applied is
        # reported so the run page can name it.
        "acknowledgement_aggregate_excess_warnings": getattr(
            acknowledged, "aggregate_excess", 0
        ) if counts is None else 0,
        "acknowledgement_deviation_excess_warnings": getattr(
            acknowledged, "deviation_excess", 0
        ) if counts is None else 0,
        "acknowledgement_aggregate_cap": getattr(
            acknowledged, "aggregate_cap", None
        ) if counts is None else None,
        # Subset held back by the dataset cap on total
        # acknowledged absolute deviation, the cap that
        # applied, and the subset whose limits are still
        # provisional recorded guards.
        "acknowledgement_aggregate_deviation_excess_warnings": (
            getattr(
                acknowledged,
                "aggregate_deviation_excess",
                0,
            )
            if counts is None else 0
        ),
        "acknowledgement_aggregate_deviation_cap": getattr(
            acknowledged, "aggregate_deviation_cap", None
        ) if counts is None else None,
        "acknowledgement_provisional_excess_warnings": getattr(
            acknowledged, "provisional_excess", 0
        ) if counts is None else 0,
        # Columns that arrived under an alias: {contract name: header
        # name in the file}. Canonical arrivals are not listed.
        "column_sources": {
            name: arrived
            for name, arrived in resolved.items()
            if arrived and arrived != name
        },
        **violations.result(),
        "column_stats": column_stats,
        "summary": {"errors": errors, "warnings": warnings},
    }
