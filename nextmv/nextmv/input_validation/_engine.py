"""
The validation engine.

It never touches files: a reader feeds it sheets row by row (`begin_sheet`,
`row`, `end_sheet`) and JSON documents (`json`), and `finish` returns the
report. Rows are never stored; `unique` and `exists_in` keep sets of value
keys, and `exists_in` values are checked once the referenced column is
complete.
"""

from dataclasses import dataclass, field
from typing import Any

from nextmv.input_validation._compile import compile_validation
from nextmv.input_validation._compiled import (
    ColumnRef,
    CompiledRule,
    CompiledValidation,
    ExistsInRef,
    FieldRef,
    TableSource,
    WhereCondition,
)
from nextmv.input_validation._js import UNDEFINED, js_round, stringify, to_string, trim
from nextmv.input_validation._json_path import PathMatch, evaluate_path, get_at_path
from nextmv.input_validation._location import (
    format_column_ref,
    get_cell_location,
    get_json_location,
    get_row_location,
    get_source_location,
)
from nextmv.input_validation._messages import describe_rule, render_message
from nextmv.input_validation._regex import to_code_units
from nextmv.input_validation._values import (
    apply_compare_op,
    compare_values,
    get_length,
    is_empty_for_required,
    is_empty_value,
    is_of_type,
    to_finding_value,
    value_key,
    values_equal,
)


@dataclass
class SheetPlan:
    file: str
    # None: the first sheet of an XLSX file, or the CSV file itself
    sheet: str | None = None


@dataclass
class ValidationPlan:
    # JSON documents to read; None is the input's single JSON document
    json_files: list[str | None]
    # sheets to stream, in this order (sheets other rules reference come first)
    sheets: list[SheetPlan]


@dataclass(eq=False)
class _RuleState:
    rule: CompiledRule
    checked: int = 0
    failed: int = 0
    findings: list[dict[str, Any]] = field(default_factory=list)
    skipped: bool = False
    # unique: value key -> where it was first seen
    seen: dict[Any, str] | None = None
    # count: number of selected rows or elements
    count: int = 0


@dataclass
class _ResolvedColumn:
    index: int
    position: int
    header: str | None


@dataclass(eq=False)
class _SourceState:
    source: TableSource
    rules: list[_RuleState] = field(default_factory=list)
    headers: list[str] | None = None
    columns: dict[ColumnRef, _ResolvedColumn] = field(default_factory=dict)
    # insertion-ordered set of missing column refs
    missing_columns: dict[ColumnRef, None] = field(default_factory=dict)
    is_missing: bool = False
    is_done: bool = False


@dataclass
class _ReferenceSet:
    label: str
    values: set[str] = field(default_factory=set)
    is_complete: bool = False
    # set when the referenced source, file or column cannot be found
    is_missing: bool = False


@dataclass
class _PendingExistsIn:
    state: _RuleState
    key: str
    value: Any
    location: dict[str, Any] | None
    column: Any = UNDEFINED
    path: Any = UNDEFINED


def _sheet_key(file: str, sheet: str | None) -> tuple:
    return (file, sheet)


def _get_field_refs(rule: CompiledRule) -> list[FieldRef]:
    refs: list[FieldRef] = []

    def add_where(condition: WhereCondition | None) -> None:
        if condition is None:
            return
        if condition.kind in ("all", "any"):
            for item in condition.conditions:
                add_where(item)
        elif condition.kind == "not":
            add_where(condition.condition)
        else:
            refs.append(condition.field)

    add_where(rule.where)
    check = rule.check
    if check.kind == "compare":
        refs.extend([check.left, check.right])
    if check.kind == "unique" and check.by:
        refs.extend(check.by)
    if check.kind == "required" and check.keys:
        refs.extend(check.keys)
    return refs


def _column_refs(refs: list[FieldRef]) -> list[ColumnRef]:
    return [ref.column for ref in refs if ref.kind == "column"]


def _reference_key(ref: ExistsInRef) -> tuple:
    if ref.kind == "table":
        return ("table", ref.source.key, ref.column)
    return ("json", ref.source.file, ref.text)


def _reference_label(ref: ExistsInRef) -> str:
    if ref.kind == "table":
        return f"{ref.source.label} › {format_column_ref(ref.column)}"
    return f"{f'{ref.source.file} › ' if ref.source.file else ''}{ref.text}"


class ValidationEngine:
    """
    Evaluates compiled rules over rows and JSON documents.

    Parameters
    ----------
    compiled : CompiledValidation
        The compiled rules.
    default_json_file_name : str, optional
        Display name of the input's single JSON document (default "input").
    """

    def __init__(self, compiled: CompiledValidation, default_json_file_name: str | None = None):
        self.compiled = compiled
        self.default_json_file_name = default_json_file_name or "input"
        self._states = [
            _RuleState(rule=rule, seen={} if rule.check.kind == "unique" else None) for rule in compiled.rules
        ]
        self._sources: dict[tuple, _SourceState] = {}
        self._sheets: dict[tuple, list[_SourceState]] = {}
        self._json_rules: dict[str | None, list[_RuleState]] = {}
        self._references: dict[tuple, _ReferenceSet] = {}
        # table columns other rules reference: source key -> columns (ordered)
        self._referenced_columns: dict[tuple, dict[ColumnRef, None]] = {}
        self._pending: dict[tuple, list[_PendingExistsIn]] = {}
        self._source_findings: list[dict[str, Any]] = []
        self._active_sheet: list[_SourceState] | None = None

        for state in self._states:
            target = state.rule.target
            check = state.rule.check
            if target.kind == "table":
                self._get_source_state(target.source).rules.append(state)
            else:
                self._json_rules.setdefault(target.source.file, []).append(state)
            if check.kind == "exists_in":
                ref = check.ref
                key = _reference_key(ref)
                if key not in self._references:
                    self._references[key] = _ReferenceSet(label=_reference_label(ref))
                if ref.kind == "table":
                    self._get_source_state(ref.source)
                    self._referenced_columns.setdefault(ref.source.key, {})[ref.column] = None
                elif ref.source.file not in self._json_rules:
                    self._json_rules[ref.source.file] = []

    def _get_source_state(self, source: TableSource) -> _SourceState:
        existing = self._sources.get(source.key)
        if existing:
            return existing
        state = _SourceState(source=source)
        self._sources[source.key] = state
        self._sheets.setdefault(_sheet_key(source.file, source.sheet), []).append(state)
        return state

    def get_rule_descriptions(self) -> list[dict[str, str]]:
        """The rules as readable sentences, in rule order."""

        return [
            {"rule": rule.name, "sentence": describe_rule(rule), "severity": rule.severity}
            for rule in self.compiled.rules
        ]

    def get_plan(self) -> ValidationPlan:
        """What the reader must provide, in the order it should provide it."""

        referenced: list[SheetPlan] = []
        others: list[SheetPlan] = []
        for states in self._sheets.values():
            source = states[0].source
            plan = SheetPlan(file=source.file, sheet=source.sheet)
            is_referenced = any(state.source.key in self._referenced_columns for state in states)
            (referenced if is_referenced else others).append(plan)
        return ValidationPlan(json_files=list(self._json_rules.keys()), sheets=referenced + others)

    # TABLES

    def sheet_missing(self, file: str, sheet: str | None, reason: str) -> None:
        """The file or sheet could not be found or read."""

        states = self._sheets.get(_sheet_key(file, sheet)) or []
        if not states:
            return
        source = states[0].source
        self._source_findings.append(
            {
                "rule": source.label,
                "severity": "error",
                "message": reason,
                "location": get_source_location(source.file, source.sheet),
            }
        )
        for state in states:
            state.is_missing = True
            state.is_done = True
            for rule_state in state.rules:
                rule_state.skipped = True
            self._mark_references_missing(state.source.key)
        self._skip_rules_with_missing_references()

    def begin_sheet(self, file: str, sheet: str | None = None) -> None:
        states = self._sheets.get(_sheet_key(file, sheet))
        self._active_sheet = [state for state in states if not state.is_done] if states is not None else None

    def row(self, row_number: int, cells: list[Any]) -> None:
        """
        One sheet row. `row_number` is the row as the user sees it (1-based,
        including the header row); cells are 0-based by column.
        """

        if self._active_sheet is None:
            return
        for state in self._active_sheet:
            header_row = state.source.header_row
            if row_number < header_row:
                continue
            if row_number == header_row:
                self._set_headers(state, cells)
                continue
            if state.headers is None:
                self._set_headers(state, [])
            self._table_row(state, row_number, cells)

    def end_sheet(self) -> None:
        if self._active_sheet is None:
            return
        for state in self._active_sheet:
            if state.headers is None:
                self._set_headers(state, [])
            state.is_done = True
            self._complete_references(state.source.key)
        self._active_sheet = None

    def _set_headers(self, state: _SourceState, cells: list[Any]) -> None:  # noqa: C901
        headers = ["" if cell is None or cell is UNDEFINED else trim(to_string(cell)) for cell in cells]
        state.headers = headers

        refs: dict[ColumnRef, None] = dict(self._referenced_columns.get(state.source.key, {}))
        for rule_state in state.rules:
            target = rule_state.rule.target
            if target.kind == "table":
                for column in target.columns:
                    refs[column] = None
            for column in _column_refs(_get_field_refs(rule_state.rule)):
                refs[column] = None

        for ref in refs:
            if isinstance(ref, int):
                header = headers[ref - 1] if ref - 1 < len(headers) else ""
                state.columns[ref] = _ResolvedColumn(index=ref - 1, position=ref, header=header or None)
                continue
            try:
                index = headers.index(ref)
            except ValueError:
                state.missing_columns[ref] = None
            else:
                state.columns[ref] = _ResolvedColumn(index=index, position=index + 1, header=ref)

        for column in state.missing_columns:
            self._source_findings.append(
                {
                    "rule": state.source.label,
                    "severity": "error",
                    "message": f"column {stringify(column)} not found",
                    "location": get_source_location(state.source.file, state.source.sheet),
                }
            )

        if state.missing_columns:
            for rule_state in state.rules:
                rule = rule_state.rule
                columns = list(rule.target.columns) if rule.target.kind == "table" else []
                columns.extend(_column_refs(_get_field_refs(rule)))
                if any(column in state.missing_columns for column in columns):
                    rule_state.skipped = True
            for column in state.missing_columns:
                reference = self._references.get(("table", state.source.key, column))
                if reference:
                    reference.is_missing = True
            self._skip_rules_with_missing_references()

    @staticmethod
    def _get_cell(state: _SourceState, cells: list[Any], column: ColumnRef) -> Any:
        resolved = state.columns.get(column)
        if resolved is None:
            return UNDEFINED
        value = cells[resolved.index] if resolved.index < len(cells) else UNDEFINED
        if isinstance(value, str):
            trimmed = trim(value)
            return UNDEFINED if trimmed == "" else trimmed
        return UNDEFINED if value is None else value

    def _table_row(self, state: _SourceState, row_number: int, cells: list[Any]) -> None:  # noqa: C901
        # a row with no values at all is not a data row
        if all(is_empty_value(cell) for cell in cells):
            return

        # reference values other rules look up
        referenced = self._referenced_columns.get(state.source.key)
        if referenced:
            for column in referenced:
                reference = self._references.get(("table", state.source.key, column))
                if not reference or reference.is_missing:
                    continue
                value = self._get_cell(state, cells, column)
                if not is_empty_value(value):
                    reference.values.add(value_key(value))

        for rule_state in state.rules:
            if rule_state.skipped:
                continue
            rule = rule_state.rule

            def get_field(field_ref: FieldRef, cells: list[Any] = cells) -> Any:
                if field_ref.kind == "column":
                    return self._get_cell(state, cells, field_ref.column)
                return UNDEFINED

            if rule.where and not self._matches_where(rule.where, get_field):
                continue
            self._check_table_row(rule_state, state, row_number, cells, get_field)

    def _check_table_row(self, rule_state: _RuleState, state: _SourceState, row_number: int, cells, get_field) -> None:  # noqa: C901
        rule = rule_state.rule
        check = rule.check
        source = state.source
        target = rule.target

        def cell_location(column: ColumnRef) -> dict[str, Any]:
            resolved = state.columns[column]
            return get_cell_location(source.file, source.sheet, row_number, resolved.position, resolved.header)

        def column_name(column: ColumnRef) -> str:
            resolved = state.columns.get(column)
            if resolved and resolved.header:
                return resolved.header
            return f"column {to_string(resolved.position if resolved else column)}"

        kind = check.kind
        if kind == "count":
            rule_state.count += 1
            return
        if kind == "compare":
            left = get_field(check.left)
            right = get_field(check.right)
            if is_empty_value(left) or is_empty_value(right):
                return
            rule_state.checked += 1
            if not apply_compare_op(left, check.op, right):
                self._fail(
                    rule_state,
                    value=left,
                    location=get_row_location(source.file, source.sheet, row_number),
                    extra={"left_value": left, "right_value": right},
                )
            return
        if kind == "unique":
            columns = _column_refs(check.by) if check.by else target.columns
            if check.by:
                values = [self._get_cell(state, cells, column) for column in columns]
                if any(is_empty_value(value) for value in values):
                    return
                self._check_unique(
                    rule_state,
                    tuple(value_key(value) for value in values),
                    f"in row {row_number}",
                    value=values[0] if len(values) == 1 else values,
                    location=get_row_location(source.file, source.sheet, row_number),
                )
                return
            for column in columns:
                value = self._get_cell(state, cells, column)
                if is_empty_value(value):
                    continue
                prefix = f"{to_string(column)}:" if len(columns) > 1 else ""
                self._check_unique(
                    rule_state,
                    f"{prefix}{value_key(value)}",
                    f"in row {row_number}",
                    value=value,
                    location=cell_location(column),
                    column=column_name(column),
                )
            return
        if kind == "required":
            columns = _column_refs(check.keys) if check.keys else target.columns
            for column in columns:
                value = self._get_cell(state, cells, column)
                rule_state.checked += 1
                if is_empty_for_required(value):
                    self._fail(rule_state, value=UNDEFINED, location=cell_location(column), column=column_name(column))
            return
        for column in target.columns:
            value = self._get_cell(state, cells, column)
            self._check_value(rule_state, value, location=cell_location(column), column=column_name(column))

    # JSON

    def json_missing(self, file: str | None, reason: str) -> None:
        """A JSON document could not be found or parsed."""

        display_file = self.default_json_file_name if file is None else file
        states = self._json_rules.get(file) or []
        self._source_findings.append(
            {
                "rule": display_file,
                "severity": "error",
                "message": reason,
                "location": {"file": display_file, "display": display_file},
            }
        )
        for state in states:
            state.skipped = True
        for key, reference in self._references.items():
            if key[0] == "json" and key[1] == file:
                reference.is_missing = True
        self._skip_rules_with_missing_references()

    def json(self, file: str | None, document: Any) -> None:  # noqa: C901
        """A parsed JSON document."""

        display_file = self.default_json_file_name if file is None else file

        # reference values first, so rules on the same document can use them
        for state in self._states:
            check = state.rule.check
            if check.kind != "exists_in" or check.ref.kind != "json":
                continue
            if check.ref.source.file != file:
                continue
            key = _reference_key(check.ref)
            reference = self._references[key]
            if reference.is_complete:
                continue
            for match in evaluate_path(document, check.ref.path):
                if not is_empty_value(match.value):
                    reference.values.add(value_key(match.value))
            reference.is_complete = True
            self._resolve_pending(key)

        for state in self._json_rules.get(file) or []:
            if state.skipped:
                continue
            rule = state.rule
            if rule.target.kind != "json":
                continue
            for match in evaluate_path(document, rule.target.path):
                element = match.value

                def get_field(field_ref: FieldRef, element: Any = element) -> Any:
                    if field_ref.kind == "path":
                        return get_at_path(element, field_ref.path)
                    return UNDEFINED

                if rule.where and not self._matches_where(rule.where, get_field):
                    continue
                self._check_json_element(state, match, display_file, get_field)

    def _check_json_element(self, rule_state: _RuleState, match: PathMatch, file: str, get_field) -> None:  # noqa: C901
        check = rule_state.rule.check
        location = get_json_location(file, match.path)
        value = match.value
        kind = check.kind

        if kind == "count":
            if value is not UNDEFINED:
                rule_state.count += 1
            return
        if kind == "required":
            if not check.keys:
                rule_state.checked += 1
                if is_empty_for_required(value):
                    self._fail(rule_state, value=UNDEFINED, location=location, path=match.path)
                return
            for key in check.keys:
                if key.kind != "path":
                    continue
                key_matches = evaluate_path(value, key.path, match.path)
                if not key_matches:
                    key_matches = [PathMatch(UNDEFINED, f"{match.path}{key.text}")]
                for key_match in key_matches:
                    rule_state.checked += 1
                    if is_empty_for_required(key_match.value):
                        self._fail(
                            rule_state,
                            value=UNDEFINED,
                            location=get_json_location(file, key_match.path),
                            path=key_match.path,
                            extra={"key": key.text},
                        )
            return
        if kind == "compare":
            left = get_field(check.left)
            right = get_field(check.right)
            if is_empty_value(left) or is_empty_value(right):
                return
            rule_state.checked += 1
            if not apply_compare_op(left, check.op, right):
                self._fail(
                    rule_state,
                    value=left,
                    location=location,
                    path=match.path,
                    extra={"left_value": left, "right_value": right},
                )
            return
        if kind == "unique":
            if check.by:
                values = [get_field(item) for item in check.by]
                if any(is_empty_value(item) for item in values):
                    return
                self._check_unique(
                    rule_state,
                    tuple(value_key(item) for item in values),
                    f"at {match.path}",
                    value=values[0] if len(values) == 1 else values,
                    location=location,
                    path=match.path,
                )
                return
            if is_empty_value(value):
                return
            self._check_unique(
                rule_state, value_key(value), f"at {match.path}", value=value, location=location, path=match.path
            )
            return
        self._check_value(rule_state, value, location=location, path=match.path)

    # CHECKS

    def _matches_where(self, condition: WhereCondition, get_field) -> bool:  # noqa: C901
        kind = condition.kind
        if kind == "all":
            return all(self._matches_where(item, get_field) for item in condition.conditions)
        if kind == "any":
            return any(self._matches_where(item, get_field) for item in condition.conditions)
        if kind == "not":
            return not self._matches_where(condition.condition, get_field)
        if kind == "empty":
            is_empty = is_empty_for_required(get_field(condition.field))
            return is_empty if condition.empty else not is_empty
        value = get_field(condition.field)
        # a comparison against an empty value is false
        if is_empty_value(value):
            return False
        op = condition.op
        if op == "equals":
            return values_equal(value, condition.value)
        if op == "not_equals":
            return not values_equal(value, condition.value)
        if op == "one_of":
            return any(values_equal(value, item) for item in condition.value)
        if op == "gt":
            return apply_compare_op(value, ">", condition.value)
        if op == "gte":
            return apply_compare_op(value, ">=", condition.value)
        if op == "lt":
            return apply_compare_op(value, "<", condition.value)
        if op == "lte":
            return apply_compare_op(value, "<=", condition.value)
        return False

    def _check_value(  # noqa: C901
        self,
        rule_state: _RuleState,
        value: Any,
        location: dict[str, Any],
        column: Any = UNDEFINED,
        path: Any = UNDEFINED,
    ) -> None:
        check = rule_state.rule.check
        if check.kind == "required":
            rule_state.checked += 1
            if is_empty_for_required(value):
                self._fail(rule_state, value=UNDEFINED, location=location, column=column, path=path)
            return

        # every other check skips empty values
        if is_empty_value(value):
            return
        rule_state.checked += 1

        passed = True
        extra: dict[str, Any] | None = None
        kind = check.kind
        if kind == "type":
            passed = is_of_type(value, check.type, check.strict)
        elif kind == "range":
            if check.min is not None:
                order = compare_values(value, check.min)
                passed = order is not None and (order > 0 if check.exclusive_min else order >= 0)
            if passed and check.max is not None:
                order = compare_values(value, check.max)
                passed = order is not None and (order < 0 if check.exclusive_max else order <= 0)
        elif kind == "one_of":
            passed = any(values_equal(value, item, check.case_insensitive) for item in check.allowed)
        elif kind == "pattern":
            if isinstance(value, str):
                text = value
            else:
                finding_value = to_finding_value(value)
                text = "" if finding_value is None or finding_value is UNDEFINED else to_string(finding_value)
            passed = check.regex.search(to_code_units(text)) is not None
        elif kind == "length":
            length = get_length(value)
            extra = {"length": length}
            passed = (check.min is None or length >= check.min) and (check.max is None or length <= check.max)
        elif kind == "exists_in":
            key = _reference_key(check.ref)
            reference = self._references[key]
            lookup = value_key(value)
            if not reference.is_complete:
                self._pending.setdefault(key, []).append(
                    _PendingExistsIn(
                        state=rule_state, key=lookup, value=value, location=location, column=column, path=path
                    )
                )
                return
            passed = lookup in reference.values
            extra = {"reference": reference.label}

        if not passed:
            self._fail(rule_state, value=value, location=location, column=column, path=path, extra=extra)

    def _check_unique(
        self,
        rule_state: _RuleState,
        key: Any,
        where: str,
        value: Any,
        location: dict[str, Any],
        column: Any = UNDEFINED,
        path: Any = UNDEFINED,
    ) -> None:
        rule_state.checked += 1
        first_seen = rule_state.seen.get(key)
        if first_seen is None:
            rule_state.seen[key] = where
            return
        self._fail(
            rule_state, value=value, location=location, column=column, path=path, extra={"first_seen": first_seen}
        )

    def _fail(
        self,
        rule_state: _RuleState,
        value: Any,
        location: dict[str, Any] | None = None,
        column: Any = UNDEFINED,
        path: Any = UNDEFINED,
        extra: dict[str, Any] | None = None,
    ) -> None:
        rule_state.failed += 1
        if len(rule_state.findings) >= self.compiled.max_findings:
            return
        rule = rule_state.rule
        finding: dict[str, Any] = {
            "rule": rule.name,
            "severity": rule.severity,
            "message": render_message(rule, value=value, column=column, path=path, extra=extra),
        }
        if value is not UNDEFINED:
            finding["value"] = to_finding_value(value)
        if location:
            finding["location"] = location
        rule_state.findings.append(finding)

    # REFERENCES

    def _complete_references(self, source_key: tuple) -> None:
        for key, reference in list(self._references.items()):
            if key[0] == "table" and key[1] == source_key:
                reference.is_complete = True
                self._resolve_pending(key)

    def _mark_references_missing(self, source_key: tuple) -> None:
        for key, reference in self._references.items():
            if key[0] == "table" and key[1] == source_key:
                reference.is_missing = True

    def _skip_rules_with_missing_references(self) -> None:
        for state in self._states:
            check = state.rule.check
            if check.kind != "exists_in":
                continue
            key = _reference_key(check.ref)
            reference = self._references.get(key)
            if reference and reference.is_missing:
                state.skipped = True
                self._pending.pop(key, None)

    def _resolve_pending(self, key: tuple) -> None:
        reference = self._references[key]
        pending = self._pending.pop(key, [])
        for item in pending:
            if item.state.skipped:
                continue
            if item.key not in reference.values:
                self._fail(
                    item.state,
                    value=item.value,
                    location=item.location,
                    column=item.column,
                    path=item.path,
                    extra={"reference": reference.label},
                )

    # REPORT

    def finish(self) -> dict[str, Any]:  # noqa: C901
        """The report: `summary`, `rules` and `findings`."""

        # sources nobody provided
        for states in list(self._sheets.values()):
            state = states[0]
            if not state.is_done and not state.is_missing:
                source = state.source
                reason = (
                    f"sheet {stringify(source.sheet)} not found"
                    if source.sheet
                    else f"file {stringify(source.file)} not found"
                )
                self.sheet_missing(source.file, source.sheet, reason)
        for key, reference in list(self._references.items()):
            if not reference.is_complete and not reference.is_missing:
                reference.is_complete = True
                self._resolve_pending(key)

        results: list[tuple[int, dict[str, Any]]] = []
        rule_findings: list[dict[str, Any]] = []
        errors = 0
        warnings = 0

        for finding in [*self.compiled.config_findings, *self._source_findings]:
            if finding["severity"] == "error":
                errors += 1
            else:
                warnings += 1

        for state in self._states:
            rule = state.rule
            if rule.check.kind == "count" and not state.skipped:
                self._finish_count(state)
            checked = state.checked
            failed = state.failed
            passed = failed == 0
            if not passed and rule.mostly < 1 and checked > 0:
                passed = (checked - failed) / checked >= rule.mostly
            if state.skipped:
                passed = False

            severity = rule.severity
            if passed and failed > 0:
                severity = "warning"
            if not state.skipped and failed > 0:
                if severity == "error":
                    errors += 1
                else:
                    warnings += 1

            result: dict[str, Any] = {
                "rule": rule.name,
                "passed": passed,
                "checked": checked,
                "failed": failed,
                "failed_percent": js_round((failed / checked) * 10000) / 100 if checked > 0 else 0,
                "reported": len(state.findings),
            }
            if state.skipped:
                result["skipped"] = True
            results.append((rule.index, result))
            for finding in state.findings:
                copy = dict(finding)
                copy["severity"] = severity
                rule_findings.append(copy)

        for skipped in self.compiled.skipped_rules:
            results.append(
                (
                    skipped.index,
                    {
                        "rule": skipped.name,
                        "passed": False,
                        "checked": 0,
                        "failed": 0,
                        "failed_percent": 0,
                        "reported": 0,
                        "skipped": True,
                    },
                )
            )

        # in the order the rules are defined (a stable sort, like Array.sort)
        results.sort(key=lambda item: item[0])
        return {
            "summary": {"errors": errors, "warnings": warnings},
            "rules": [result for _, result in results],
            "findings": [*self.compiled.config_findings, *self._source_findings, *rule_findings],
        }

    def _finish_count(self, state: _RuleState) -> None:
        rule = state.rule
        check = rule.check
        count = state.count
        state.checked = 1
        if (check.min is None or count >= check.min) and (check.max is None or count <= check.max):
            return
        target = rule.target
        if target.kind == "table":
            location = get_source_location(target.source.file, target.source.sheet)
        else:
            file = self.default_json_file_name if target.source.file is None else target.source.file
            location = get_json_location(file, target.text)
        self._fail(
            state,
            value=count,
            location=location,
            path=target.text if target.kind == "json" else UNDEFINED,
            extra={"count": count, "unit": "rows" if target.kind == "table" else "elements"},
        )


def create_validation_engine(raw_config: Any, default_json_file_name: str | None = None) -> ValidationEngine:
    """Compiles the rules and creates an engine for them."""

    return ValidationEngine(compile_validation(raw_config), default_json_file_name)
