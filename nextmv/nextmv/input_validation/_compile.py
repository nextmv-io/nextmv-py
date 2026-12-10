"""
Turns the `validation` object into compiled rules.

It expands the `columns` shorthand into `<source>.<column>.<check>` rules and
applies the defaults. Anything it does not support becomes a warning finding.
"""

import re
from typing import Any

from nextmv.input_validation._compiled import (
    Check,
    ColumnField,
    ColumnRef,
    CompiledRule,
    CompiledValidation,
    ExistsInRef,
    FieldRef,
    JsonSource,
    PathField,
    RuleTarget,
    SkippedRule,
    TableSource,
    WhereCondition,
)
from nextmv.input_validation._dates import (
    DEFAULT_TIMEZONE,
    UTC,
    TimeZoneError,
    Zone,
    get_zone,
    parse_date,
    parse_datetime,
)
from nextmv.input_validation._js import (
    UNDEFINED,
    is_integer_number,
    is_number,
    is_record,
    keys,
    stringify_text,
    to_string,
    trim,
    truthy,
)
from nextmv.input_validation._json_path import PathSyntaxError, parse_path
from nextmv.input_validation._regex import PatternError, compile_pattern
from nextmv.input_validation._values import COMPARE_OPS, VALUE_TYPES

DEFAULT_ENFORCE = "warn"
DEFAULT_MAX_FINDINGS = 100
# findings about the rules themselves (not about the data) use this name
CONFIG_RULE_NAME = "validation"

CHECK_KINDS = ["required", "type", "range", "one_of", "pattern", "length", "unique", "count", "exists_in", "compare"]

_RULE_KEYS = {
    "name",
    "description",
    "severity",
    "message",
    "where",
    "mostly",
    "in",
    "column",
    "path",
    # modifiers of a check
    "strict_type",
    "case_insensitive",
}
_TOP_LEVEL_KEYS = {"enforce", "max_findings", "timezone", "sources", "rules"}
_SOURCE_KEYS = {"file", "sheet", "header_row", "delimiter", "timezone", "columns"}
DEFAULT_DELIMITER = ","
_SHORTHAND_MODIFIER_KEYS = {"severity", "message", "description", "where", "mostly", "strict_type", "case_insensitive"}
_WHERE_OPS = ["equals", "not_equals", "one_of", "gt", "gte", "lt", "lte"]
_NEEDS_VALUE = ["type", "range", "one_of", "pattern", "length", "exists_in"]
_DIGITS = re.compile(r"[0-9]+")


class RuleError(Exception):
    """A rule that cannot be compiled; the message becomes a warning."""

    @property
    def text(self) -> str:
        return str(self.args[0]) if self.args else ""


def _get(obj: Any, key: str) -> Any:
    """`obj[key]` on a plain object, undefined when missing."""

    if isinstance(obj, dict):
        return obj.get(key, UNDEFINED)
    return UNDEFINED


def get_file_extension(file: str) -> str:
    base = file.split("/")[-1] or ""
    dot = base.rfind(".")
    return "" if dot == -1 else base[dot + 1 :].lower()


def is_json_file(file: str) -> bool:
    return get_file_extension(file) == "json"


class _Context:
    def __init__(self) -> None:
        self.sources: dict[str, Any] = {}
        self.table_sources: dict[tuple, TableSource] = {}
        self.findings: list[dict[str, Any]] = []
        # the top-level time zone
        self.zone: Zone = UTC

    def warn(self, rule: str, message: str) -> None:
        self.findings.append({"rule": rule, "severity": "warning", "message": message})


def _get_table_source(
    context: _Context, file: str, sheet: str | None, header_row: int, delimiter: str, zone: Zone, label: str
) -> TableSource:
    is_csv = get_file_extension(file) == "csv"
    sheet = None if is_csv else sheet
    delimiter = delimiter if is_csv else None
    key = (file, sheet, header_row, delimiter, zone.name)
    existing = context.table_sources.get(key)
    if existing:
        return existing
    source = TableSource(
        key=key, label=label, file=file, sheet=sheet, header_row=header_row, delimiter=delimiter, zone=zone
    )
    context.table_sources[key] = source
    return source


def _parse_header_row(value: Any) -> int:
    if value is UNDEFINED:
        return 1
    if is_integer_number(value) and value >= 0:
        return int(value)
    raise RuleError(f"header_row must be a whole number, got {to_string(value)}")


def parse_timezone(value: Any) -> Zone | None:
    """The zone named by `value`, or None if it is not an IANA time zone name."""

    if not isinstance(value, str) or not value:
        return None
    try:
        return get_zone(value)
    except TimeZoneError:
        return None


def _source_zone(context: _Context, source: dict, owner: str) -> Zone:
    raw = _get(source, "timezone")
    if raw is UNDEFINED:
        return context.zone
    zone = parse_timezone(raw)
    if zone is None:
        raise RuleError(f"{owner} has an invalid timezone {stringify_text(raw)}")
    return zone


def _source_delimiter(source: dict, owner: str) -> str:
    raw = _get(source, "delimiter")
    if raw is UNDEFINED:
        return DEFAULT_DELIMITER
    if not isinstance(raw, str) or len(raw) != 1 or raw in '"\r\n':
        raise RuleError(f"{owner} has an invalid delimiter {stringify_text(raw)} (it must be one character)")
    return raw


def _resolve_source(context: _Context, source: dict, owner: str, label: str) -> tuple[str, Any]:
    file = _get(source, "file")
    zone = _source_zone(context, source, owner)
    if is_json_file(file):
        return "json", JsonSource(file=file, zone=zone)
    sheet = _get(source, "sheet")
    return "table", _get_table_source(
        context,
        file,
        sheet if isinstance(sheet, str) else None,
        _parse_header_row(_get(source, "header_row")),
        _source_delimiter(source, owner),
        zone,
        label,
    )


def _resolve_in(context: _Context, value: Any, has_path: bool) -> tuple[str, Any]:
    if value is UNDEFINED:
        if has_path:
            return "json", JsonSource(zone=context.zone)
        raise RuleError('the rule selects no data (add "in" or "path")')
    if isinstance(value, str):
        # source names are plain keys of "sources"
        named = context.sources[value] if value in context.sources else UNDEFINED
        if truthy(named):
            file = _get(named, "file")
            if not isinstance(file, str) or not file:
                raise RuleError(f'source "{value}" has no file')
            return _resolve_source(context, named, f'source "{value}"', value)
        # a file name used directly
        if is_json_file(value):
            return "json", JsonSource(file=value, zone=context.zone)
        raise RuleError(f'source "{value}" is not defined in sources')
    if is_record(value):
        if "columns" in value:
            raise RuleError('inline "in" cannot use "columns"; define a named source instead')
        file = _get(value, "file")
        sheet = _get(value, "sheet")
        if not isinstance(file, str) or not file:
            raise RuleError('"in" needs a file')
        label = f"{file} › {sheet}" if isinstance(sheet, str) else file
        return _resolve_source(context, value, '"in"', label)
    raise RuleError('"in" must be a source name or {file, sheet}')


def _parse_column_ref(value: Any) -> ColumnRef:
    if is_integer_number(value) and value >= 1:
        return int(value)
    if isinstance(value, str) and trim(value) != "":
        return trim(value)
    raise RuleError(f"a column must be a header name or a 1-based position, got {stringify_text(value)}")


def _parse_json_path(text: str):
    try:
        return parse_path(text)
    except PathSyntaxError as error:
        raise RuleError(str(error)) from None


def _parse_field_ref(value: Any, kind: str) -> FieldRef:
    if kind == "table":
        return ColumnField(column=_parse_column_ref(value))
    if not isinstance(value, str):
        raise RuleError(f"a path must be a string, got {stringify_text(value)}")
    return PathField(path=_parse_json_path(value), text=trim(value))


def _parse_where_field(condition: dict, kind: str) -> FieldRef:
    if kind == "table":
        if "column" not in condition:
            raise RuleError('a "where" condition on a table needs "column"')
        return _parse_field_ref(condition["column"], kind)
    if "path" not in condition:
        raise RuleError('a "where" condition on JSON needs "path"')
    return _parse_field_ref(condition["path"], kind)


def parse_where(value: Any, kind: str) -> WhereCondition:
    if not is_record(value):
        raise RuleError('"where" must be an object')
    if "all" in value or "any" in value:
        key = "all" if "all" in value else "any"
        items = value[key]
        if not isinstance(items, list):
            raise RuleError(f'"where.{key}" must be a list')
        return WhereCondition(kind=key, conditions=[parse_where(item, kind) for item in items])
    if "not" in value:
        return WhereCondition(kind="not", condition=parse_where(value["not"], kind))

    field = _parse_where_field(value, kind)
    if "empty" in value or "not_empty" in value:
        is_empty = value["empty"] is not False if "empty" in value else value["not_empty"] is False
        return WhereCondition(kind="empty", field=field, empty=is_empty)
    op = next((candidate for candidate in _WHERE_OPS if candidate in value), None)
    if op is None:
        extra = [key for key in keys(value) if key not in ("column", "path")]
        if extra:
            raise RuleError('"where" uses unsupported condition ' + ", ".join(f'"{key}"' for key in extra))
        raise RuleError('"where" needs a condition (equals, one_of, gt, empty, ...)')
    if op == "one_of" and not isinstance(value["one_of"], list):
        raise RuleError('"where.one_of" must be a list')
    if op in ("gt", "gte", "lt", "lte"):
        _check_bound(value[op], f'"where" {op}')
    return WhereCondition(kind="compare", field=field, op=op, value=value[op])


def _check_bound(value: Any, owner: str) -> None:
    """An order bound must be a number or a strict ISO 8601 date or datetime (there are no text ranges)."""

    if is_number(value):
        return
    if isinstance(value, str) and (parse_date(value) or parse_datetime(value)):
        return
    raise RuleError(f"{owner} {stringify_text(value)} is not a number or an ISO 8601 date")


def _present(value: Any) -> Any:
    return None if value is None or value is UNDEFINED else value


def _parse_bounds(value: Any, name: str) -> tuple[Any, Any]:
    """(min, max), None where a bound is not given."""

    if isinstance(value, list):
        if len(value) != 2:
            raise RuleError(f'"{name}" as a list needs [min, max]')
        return _present(value[0]), _present(value[1])
    if is_record(value):
        return _present(_get(value, "min")), _present(_get(value, "max"))
    raise RuleError(f'"{name}" must be [min, max] or {{min, max}}')


def _assert_count_bound(value: Any, owner: str) -> Any:
    """A `length` or `count` bound: a whole number of 0 or more (42.0 counts as whole)."""

    if value is None:
        return None
    if is_integer_number(value) and value >= 0:
        return int(value) if value < 2**63 else value
    raise RuleError(f"{owner} {stringify_text(value)} is not a whole number of 0 or more")


def _parse_check(kind: str, arg: Any, rule: dict, target_kind: str, context: _Context, has_column: bool) -> Check:  # noqa: C901
    if kind == "required":
        if arg is True:
            return Check(kind=kind)
        if arg is False:
            raise RuleError('"required: false" checks nothing')
        if isinstance(arg, list) and arg:
            return Check(kind=kind, keys=[_parse_field_ref(item, target_kind) for item in arg])
        raise RuleError('"required" must be true or a list of keys')

    if kind == "type":
        if not isinstance(arg, str) or arg not in VALUE_TYPES:
            raise RuleError(f'"type" must be one of {", ".join(VALUE_TYPES)}, got {stringify_text(arg)}')
        return Check(kind=kind, type=arg, strict=target_kind == "json" and _get(rule, "strict_type") is True)

    if kind == "range":
        minimum, maximum = _parse_bounds(arg, "range")
        min_name, max_name = "min", "max"
        exclusive_min = False
        exclusive_max = False
        if is_record(arg):
            ex_min = _get(arg, "exclusive_min")
            ex_max = _get(arg, "exclusive_max")
            if ex_min is True:
                exclusive_min = True
            elif ex_min is not UNDEFINED and ex_min is not False and ex_min is not None:
                minimum, min_name = ex_min, "exclusive_min"
                exclusive_min = True
            if ex_max is True:
                exclusive_max = True
            elif ex_max is not UNDEFINED and ex_max is not False and ex_max is not None:
                maximum, max_name = ex_max, "exclusive_max"
                exclusive_max = True
        if minimum is None and maximum is None:
            raise RuleError('"range" needs a min or a max')
        for bound, name in ((minimum, min_name), (maximum, max_name)):
            if bound is not None:
                _check_bound(bound, f'"range" {name}')
        return Check(kind=kind, min=minimum, max=maximum, exclusive_min=exclusive_min, exclusive_max=exclusive_max)

    if kind == "one_of":
        if not isinstance(arg, list):
            raise RuleError('"one_of" must be a list')
        return Check(kind=kind, allowed=arg, case_insensitive=_get(rule, "case_insensitive") is True)

    if kind == "pattern":
        if not isinstance(arg, str):
            raise RuleError('"pattern" must be a string')
        try:
            regex = compile_pattern(arg)
        except PatternError as error:
            raise RuleError(f'"pattern" {error}') from None
        return Check(kind=kind, pattern=arg, regex=regex)

    if kind in ("length", "count"):
        minimum, maximum = _parse_bounds(arg, kind)
        if minimum is None and maximum is None:
            raise RuleError(f'"{kind}" needs a min or a max')
        return Check(
            kind=kind,
            min=_assert_count_bound(minimum, f'"{kind}" min'),
            max=_assert_count_bound(maximum, f'"{kind}" max'),
        )

    if kind == "unique":
        if arg is True:
            if target_kind == "table" and not has_column:
                raise RuleError('"unique: true" on a table needs a "column"')
            return Check(kind=kind)
        by = _get(arg, "by")
        if is_record(arg) and isinstance(by, list) and by:
            return Check(kind=kind, by=[_parse_field_ref(item, target_kind) for item in by])
        raise RuleError('"unique" must be true or {by: [...]}')

    if kind == "exists_in":
        if not is_record(arg):
            raise RuleError('"exists_in" must be {in, column} or {path}')
        path = _get(arg, "path")
        if path is not UNDEFINED:
            if not isinstance(path, str):
                raise RuleError('"exists_in.path" must be a string')
            source = JsonSource()
            arg_in = _get(arg, "in")
            rule_in = _get(rule, "in")
            if arg_in is UNDEFINED and target_kind == "table":
                # a table rule has no JSON document of its own to look the path up in
                raise RuleError('"exists_in" with "path" needs "in" when the rule checks a table')
            if arg_in is not UNDEFINED:
                resolved_kind, resolved = _resolve_in(context, arg_in, True)
                if resolved_kind != "json":
                    raise RuleError('"exists_in.path" needs a JSON file')
                source = resolved
            elif rule_in is not UNDEFINED and target_kind == "json":
                resolved_kind, resolved = _resolve_in(context, rule_in, True)
                if resolved_kind == "json":
                    source = resolved
            ref = ExistsInRef(kind="json", source=source, path=_parse_json_path(path), text=trim(path))
        else:
            arg_in = _get(arg, "in")
            column = _get(arg, "column")
            if arg_in is UNDEFINED or column is UNDEFINED:
                raise RuleError('"exists_in" needs "in" and "column", or "path"')
            resolved_kind, resolved = _resolve_in(context, arg_in, False)
            if resolved_kind != "table":
                raise RuleError('"exists_in.column" needs a table source')
            ref = ExistsInRef(kind="table", source=resolved, column=_parse_column_ref(column))
        return Check(kind=kind, ref=ref)

    # compare
    if not is_record(arg):
        raise RuleError('"compare" must be {left, op, right}')
    left = _get(arg, "left")
    op = _get(arg, "op")
    right = _get(arg, "right")
    if not isinstance(op, str) or op not in COMPARE_OPS:
        raise RuleError(f'"compare.op" must be one of {" ".join(COMPARE_OPS)}')
    if left is UNDEFINED or right is UNDEFINED:
        raise RuleError('"compare" needs "left" and "right"')
    return Check(
        kind=kind,
        left=_parse_field_ref(left, target_kind),
        op=op,
        right=_parse_field_ref(right, target_kind),
    )


def _undefined_if_none(value: Any) -> Any:
    return UNDEFINED if value is None else value


def _get_check_args(check: Check, raw: Any) -> dict[str, Any]:
    args: dict[str, Any] = dict(raw) if is_record(raw) else {}
    if check.kind in ("range", "length", "count"):
        args["min"] = _undefined_if_none(check.min)
        args["max"] = _undefined_if_none(check.max)
        return args
    if check.kind == "one_of":
        return {"allowed": ", ".join(to_string(item) for item in check.allowed)}
    if check.kind == "pattern":
        return {"pattern": check.pattern}
    if check.kind == "type":
        return {"type": check.type}
    return args


def _compile_rule(context: _Context, rule: dict, index: int, name: str) -> CompiledRule:  # noqa: C901
    rule_keys = keys(rule)
    check_keys = [key for key in rule_keys if key in CHECK_KINDS]
    unknown_keys = [key for key in rule_keys if key not in _RULE_KEYS and key not in CHECK_KINDS]
    for key in unknown_keys:
        context.warn(name, f"rule {name} uses unsupported check {key}")
    if not check_keys:
        raise RuleError("" if unknown_keys else f"rule {name} has no check")
    if len(check_keys) > 1:
        raise RuleError(f"rule {name} has more than one check ({', '.join(check_keys)})")
    kind = check_keys[0]

    severity = "error"
    raw_severity = _get(rule, "severity")
    if raw_severity is not UNDEFINED:
        if raw_severity in ("error", "warning") and isinstance(raw_severity, str):
            severity = raw_severity
        else:
            context.warn(name, f"rule {name} uses unsupported severity {stringify_text(raw_severity)}; using error")
    mostly: float = 1
    raw_mostly = _get(rule, "mostly")
    if raw_mostly is not UNDEFINED:
        if is_number(raw_mostly) and 0 < raw_mostly <= 1:
            mostly = raw_mostly
        else:
            context.warn(name, f"rule {name} has an invalid mostly {stringify_text(raw_mostly)}; using 1")

    raw_path = _get(rule, "path")
    raw_column = _get(rule, "column")
    has_path = isinstance(raw_path, str)
    target_kind, source = _resolve_in(context, _get(rule, "in"), has_path)
    if target_kind == "table":
        if has_path:
            raise RuleError(f'rule {name} uses "path" on a table; use "column"')
        if raw_column is UNDEFINED:
            columns: list[ColumnRef] = []
        else:
            items = raw_column if isinstance(raw_column, list) else [raw_column]
            columns = [_parse_column_ref(item) for item in items]
        target = RuleTarget(kind="table", source=source, columns=columns)
    else:
        if raw_column is not UNDEFINED:
            raise RuleError(f'rule {name} uses "column" on JSON; use "path"')
        text = trim(raw_path) if has_path else "."
        target = RuleTarget(kind="json", source=source, path=_parse_json_path(text), text=text)

    has_column = target.kind == "table" and len(target.columns) > 0
    if target.kind == "table" and kind in _NEEDS_VALUE and not has_column:
        raise RuleError(f'rule {name} needs a "column" for {kind}')
    if target.kind == "table" and kind == "required" and rule.get("required") is True and not has_column:
        raise RuleError(f'rule {name} needs a "column" for required')

    check = _parse_check(kind, rule[kind], rule, target.kind, context, has_column)

    message = _get(rule, "message")
    description = _get(rule, "description")
    if message is not UNDEFINED and not isinstance(message, str):
        context.warn(name, f"rule {name} has a message that is not a string")
    if description is not UNDEFINED and not isinstance(description, str):
        context.warn(name, f"rule {name} has a description that is not a string")

    where = _get(rule, "where")
    return CompiledRule(
        index=index,
        name=name,
        description=description if isinstance(description, str) else None,
        severity=severity,
        message=message if isinstance(message, str) else None,
        mostly=mostly,
        where=None if where is UNDEFINED else parse_where(where, target.kind),
        target=target,
        check=check,
        args=_get_check_args(check, rule[kind]),
    )


def expand_columns_shorthand(sources: dict[str, Any], context: _Context) -> list[Any]:
    """Expands `sources.<s>.columns.<c>: {check: arg}` into rules."""

    rules: list[Any] = []
    for source_name in keys(sources):
        source = sources[source_name]
        if not is_record(source) or "columns" not in source:
            continue
        columns = source["columns"]
        if not is_record(columns):
            context.findings.append(
                {
                    "rule": CONFIG_RULE_NAME,
                    "severity": "warning",
                    "message": f'source {source_name} has "columns" that is not an object',
                }
            )
            continue
        for column_key in keys(columns):
            checks = columns[column_key]
            if not is_record(checks):
                context.findings.append(
                    {
                        "rule": CONFIG_RULE_NAME,
                        "severity": "warning",
                        "message": f"source {source_name} column {column_key} must map checks to arguments",
                    }
                )
                continue
            column: ColumnRef = int(column_key) if _DIGITS.fullmatch(column_key) else column_key
            modifiers = {key: checks[key] for key in keys(checks) if key in _SHORTHAND_MODIFIER_KEYS}
            for check in keys(checks):
                if check in _SHORTHAND_MODIFIER_KEYS:
                    continue
                rule = dict(modifiers)
                rule["name"] = f"{source_name}.{column_key}.{check}"
                rule["in"] = source_name
                rule["column"] = column
                rule[check] = checks[check]
                rules.append(rule)
    return rules


def compile_validation(raw: Any) -> CompiledValidation:  # noqa: C901
    """
    Turns the `validation` object into compiled rules. Never raises: anything
    it cannot use becomes a warning finding, and the rule is skipped.
    """

    context = _Context()
    skipped_rules: list[SkippedRule] = []

    if not is_record(raw):
        findings = []
        if raw is not None and raw is not UNDEFINED:
            findings.append(
                {"rule": CONFIG_RULE_NAME, "severity": "warning", "message": "the validation rules must be an object"}
            )
        return CompiledValidation(DEFAULT_ENFORCE, DEFAULT_MAX_FINDINGS, [], findings, skipped_rules)

    for key in keys(raw):
        if key not in _TOP_LEVEL_KEYS:
            context.warn(CONFIG_RULE_NAME, f"validation uses unsupported key {key}")

    enforce = DEFAULT_ENFORCE
    raw_enforce = _get(raw, "enforce")
    if raw_enforce is not UNDEFINED:
        if isinstance(raw_enforce, str) and raw_enforce in ("none", "warn", "block"):
            enforce = raw_enforce
        else:
            context.warn(
                CONFIG_RULE_NAME,
                f"validation uses unsupported enforce {stringify_text(raw_enforce)}; using {DEFAULT_ENFORCE}",
            )

    max_findings = DEFAULT_MAX_FINDINGS
    raw_max = _get(raw, "max_findings")
    if raw_max is not UNDEFINED:
        if is_integer_number(raw_max) and raw_max >= 1:
            max_findings = int(raw_max) if raw_max < 2**63 else raw_max
        else:
            context.warn(
                CONFIG_RULE_NAME,
                f"validation has an invalid max_findings {stringify_text(raw_max)} (it must be a positive whole "
                f"number); using {DEFAULT_MAX_FINDINGS}",
            )

    raw_zone = _get(raw, "timezone")
    if raw_zone is not UNDEFINED:
        zone = parse_timezone(raw_zone)
        if zone is None:
            context.warn(
                CONFIG_RULE_NAME,
                f"validation has an invalid timezone {stringify_text(raw_zone)}; using {DEFAULT_TIMEZONE}",
            )
        else:
            context.zone = zone

    raw_sources = _get(raw, "sources")
    if raw_sources is not UNDEFINED:
        if is_record(raw_sources):
            context.sources = raw_sources
            for source_name in keys(raw_sources):
                source = raw_sources[source_name]
                if not is_record(source):
                    context.warn(CONFIG_RULE_NAME, f"source {source_name} must be an object")
                    continue
                for key in keys(source):
                    if key not in _SOURCE_KEYS:
                        context.warn(CONFIG_RULE_NAME, f"source {source_name} uses unsupported key {key}")
        else:
            context.warn(CONFIG_RULE_NAME, '"sources" must be an object')

    rule_configs = expand_columns_shorthand(context.sources, context)
    raw_rules = _get(raw, "rules")
    if raw_rules is not UNDEFINED:
        if isinstance(raw_rules, list):
            rule_configs.extend(raw_rules)
        else:
            context.warn(CONFIG_RULE_NAME, '"rules" must be a list')

    rules: list[CompiledRule] = []
    used_names: set[str] = set()
    for index, rule_config in enumerate(rule_configs):
        if not is_record(rule_config):
            context.warn(CONFIG_RULE_NAME, f"rule {index + 1} must be an object")
            continue
        raw_name = _get(rule_config, "name")
        name = trim(raw_name) if isinstance(raw_name, str) and trim(raw_name) else ""
        if not name:
            name = f"rule {index + 1}"
            context.warn(name, f"rule {index + 1} has no name")
        if name in used_names:
            suffix = 2
            while f"{name} ({suffix})" in used_names:
                suffix += 1
            renamed = f"{name} ({suffix})"
            context.warn(renamed, f"rule name {name} is used more than once; this one is shown as {renamed}")
            name = renamed
        used_names.add(name)

        try:
            rules.append(_compile_rule(context, rule_config, index, name))
        except RuleError as error:
            if error.text:
                context.warn(name, error.text)
            skipped_rules.append(SkippedRule(index=index, name=name, reason=error.text or "unsupported check"))

    return CompiledValidation(enforce, max_findings, rules, context.findings, skipped_rules)
