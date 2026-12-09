"""Default messages, `{...}` message templates and readable rule sentences."""

import re
from typing import Any

from nextmv.input_validation._compiled import Check, ColumnRef, CompiledRule, FieldRef, WhereCondition
from nextmv.input_validation._js import OBJECT_PROTOTYPE_KEYS, UNDEFINED, js_round, to_string
from nextmv.input_validation._json_path import format_path
from nextmv.input_validation._location import format_column_ref
from nextmv.input_validation._values import format_arg, format_value

_TEMPLATE_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_WHERE_WORDS = {
    "equals": "is",
    "not_equals": "is not",
    "one_of": "is one of",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
}


def _format_field(field: FieldRef) -> str:
    return format_column_ref(field.column) if field.kind == "column" else field.text


def _format_bounds(minimum: Any, maximum: Any, exclusive_min: bool = False, exclusive_max: bool = False) -> str:
    lower = "" if minimum is None else format_arg(minimum)
    upper = "" if maximum is None else format_arg(maximum)
    return f"{'(' if exclusive_min else '['}{lower}, {upper}{')' if exclusive_max else ']'}"


def _describe_bounds(minimum: Any, maximum: Any, exclusive_min: bool = False, exclusive_max: bool = False) -> str:
    """ "between -180 and 180", "at least 1", "greater than 0", ..."""

    lower = None if minimum is None else f"{'greater than' if exclusive_min else 'at least'} {format_arg(minimum)}"
    upper = None if maximum is None else f"{'less than' if exclusive_max else 'at most'} {format_arg(maximum)}"
    if lower and upper:
        if not exclusive_min and not exclusive_max:
            return f"between {format_arg(minimum)} and {format_arg(maximum)}"
        return f"{lower} and {upper}"
    return lower or upper or "undefined"


def _get_target_subject(rule: CompiledRule, columns: list[ColumnRef] | None = None) -> str:
    target = rule.target
    if target.kind == "table":
        items = target.columns if columns is None else columns
        if not items:
            return target.source.label
        return f"{target.source.label} › {', '.join(format_column_ref(column) for column in items)}"
    path = format_path(target.path) if target.path else "the input"
    return f"{target.source.file} › {path}" if target.source.file else path


def _describe_where(condition: WhereCondition) -> str:
    if condition.kind == "all":
        return " and ".join(_describe_where(item) for item in condition.conditions)
    if condition.kind == "any":
        return " or ".join(_describe_where(item) for item in condition.conditions)
    if condition.kind == "not":
        return f"not ({_describe_where(condition.condition)})"
    if condition.kind == "empty":
        return f"{_format_field(condition.field)} is {'empty' if condition.empty else 'not empty'}"
    field = _format_field(condition.field)
    if condition.op == "one_of" and isinstance(condition.value, list):
        value = ", ".join(format_arg(item) for item in condition.value)
    else:
        value = format_arg(condition.value)
    return f"{field} {_WHERE_WORDS[condition.op]} {value}"


def _type_words(value_type: str) -> str:
    return "an integer" if value_type == "integer" else f"a {value_type}"


def _describe_check(check: Check, is_table: bool) -> str:  # noqa: C901
    kind = check.kind
    if kind == "required":
        return f"must have {', '.join(_format_field(key) for key in check.keys)}" if check.keys else "is required"
    if kind == "type":
        return f"must be {_type_words(check.type)}{' (no conversion)' if check.strict else ''}"
    if kind == "range":
        return f"must be {_describe_bounds(check.min, check.max, check.exclusive_min, check.exclusive_max)}"
    if kind == "one_of":
        allowed = ", ".join(format_arg(item) for item in check.allowed)
        return f"must be one of {allowed}{' (any case)' if check.case_insensitive else ''}"
    if kind == "pattern":
        return f"must match {check.pattern}"
    if kind == "length":
        return f"must have a length {_describe_bounds(check.min, check.max)}"
    if kind == "unique":
        return (
            f"must be unique by {', '.join(_format_field(item) for item in check.by)}" if check.by else "must be unique"
        )
    if kind == "count":
        return f"must have {_describe_bounds(check.min, check.max)} {'rows' if is_table else 'elements'}"
    if kind == "exists_in":
        ref = check.ref
        if ref.kind == "table":
            return f"must exist in {ref.source.label} › {format_column_ref(ref.column)}"
        return f"must exist in {f'{ref.source.file} › ' if ref.source.file else ''}{ref.text}"
    return f"must have {_format_field(check.left)} {check.op} {_format_field(check.right)}"


def describe_rule(rule: CompiledRule) -> str:
    """The default readable sentence, e.g. `stops › lon must be between -180 and 180`."""

    if rule.description:
        return rule.description
    is_table = rule.target.kind == "table"
    check = rule.check
    subject = _get_target_subject(rule, []) if check.kind in ("count", "compare") else _get_target_subject(rule)
    sentence = f"{subject} {_describe_check(check, is_table)}"
    if rule.where:
        sentence += f" where {_describe_where(rule.where)}"
    if rule.mostly < 1:
        percent = js_round(rule.mostly * 10000) / 100
        sentence += f" (for at least {to_string(percent)}% of values)"
    return sentence


def _default_message(rule: CompiledRule, value: Any, extra: dict[str, Any]) -> str:
    check = rule.check
    text = format_value(value)
    kind = check.kind
    if kind == "required":
        key = extra.get("key", UNDEFINED)
        return f"{to_string(key)} is missing" if key not in (UNDEFINED, None, "") else "value is missing"
    if kind == "type":
        return f"value {text} is not {_type_words(check.type)}"
    if kind == "range":
        bounds = _format_bounds(check.min, check.max, check.exclusive_min, check.exclusive_max)
        return f"value {text} is out of range {bounds}"
    if kind == "one_of":
        return f"value {text} is not one of {', '.join(format_arg(item) for item in check.allowed)}"
    if kind == "pattern":
        return f"value {text} does not match {check.pattern}"
    if kind == "length":
        length = to_string(extra.get("length", UNDEFINED))
        return f"length {length} of value {text} is out of range {_format_bounds(check.min, check.max)}"
    if kind == "unique":
        return f"value {text} is a duplicate (first seen {to_string(extra.get('first_seen', UNDEFINED))})"
    if kind == "count":
        count = to_string(extra.get("count", UNDEFINED))
        unit = to_string(extra.get("unit", UNDEFINED))
        return f"found {count} {unit}, expected {_describe_bounds(check.min, check.max)}"
    if kind == "exists_in":
        return f"value {text} is not found in {to_string(extra.get('reference', UNDEFINED))}"
    left = format_value(extra.get("left_value", UNDEFINED))
    right = format_value(extra.get("right_value", UNDEFINED))
    return f"{_format_field(check.left)} {left} is not {check.op} {_format_field(check.right)} {right}"


def _prototype_value(key: str) -> str:
    """How a template placeholder named after an Object.prototype member renders."""

    if key == "__proto__":
        return "{}"
    if key == "constructor":
        return "function Object() { [native code] }"
    return f"function {key}() {{ [native code] }}"


def render_message(
    rule: CompiledRule,
    value: Any = UNDEFINED,
    column: Any = UNDEFINED,
    path: Any = UNDEFINED,
    extra: dict[str, Any] | None = None,
) -> str:
    """Fills `{value}`, `{column}`, `{path}` and the check's arguments."""

    if rule.message is None or rule.message == "":
        return _default_message(rule, value, extra or {})
    values: dict[str, Any] = dict(rule.args)
    values.update(extra or {})
    values["column"] = column
    values["path"] = path
    values["rule"] = rule.name

    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key == "value":
            return format_arg("" if value is UNDEFINED or value is None else value)
        if key not in values:
            if key in OBJECT_PROTOTYPE_KEYS:
                return _prototype_value(key)
            return match.group(0)
        replacement = values[key]
        if replacement is UNDEFINED:
            return match.group(0)
        if isinstance(replacement, list):
            return ", ".join(format_arg(item) for item in replacement)
        return format_arg(replacement)

    return _TEMPLATE_PLACEHOLDER.sub(replace, rule.message)
