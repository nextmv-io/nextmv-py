"""
Value helpers shared by every check.

Numbers are float64, dates are ISO 8601 strings or native (Excel) dates, and
conversion is strict: "42" is an integer, "42.5" and "4e1" are not.
"""

import math
import re
from typing import Any

from nextmv.input_validation._js import (
    UNDEFINED,
    JsDate,
    date_utc,
    days_from_civil,
    is_finite_number,
    is_integer_number,
    is_number,
    is_object,
    string_less_than,
    stringify,
    to_string,
    trim,
    utf16_length,
    utf16_slice,
)

# "42" and "42.0" (the text of 42.0) are integers; "42.5" and "4e1" are not
_INTEGER_STRING = re.compile(r"[+-]?[0-9]+(\.0+)?")
_NUMBER_STRING = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
_DATE_STRING = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_DATETIME_STRING = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})(:([0-9]{2})(\.[0-9]+)?)?(Z|[+-][0-9]{2}:?[0-9]{2})?"
)
# a number written the way String(number) writes it, so "1.0" and 1 match but
# "007" keeps its leading zeros
_CANONICAL_NUMBER_STRING = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?")
_TRAILING_ZERO_NUMBER = re.compile(r"-?[0-9]+\.[0-9]*0")

VALUE_TYPES = ["string", "integer", "number", "boolean", "date", "datetime"]
COMPARE_OPS = ["==", "!=", "<", "<=", ">", ">="]


def is_empty_value(value: Any) -> bool:
    """Missing, null, or a string that is empty after trimming."""

    return value is UNDEFINED or value is None or (isinstance(value, str) and trim(value) == "")


def is_empty_for_required(value: Any) -> bool:
    """Used by `required`: also treats empty JSON arrays and objects as empty."""

    if is_empty_value(value):
        return True
    if isinstance(value, list):
        return len(value) == 0
    if isinstance(value, dict):
        return len(value) == 0
    return False


def is_valid_date(value: Any) -> bool:
    return isinstance(value, JsDate) and value.is_valid()


def _is_valid_calendar_date(year: int, month: int, day: int) -> bool:
    if month < 1 or month > 12 or day < 1:
        return False
    # new Date(Date.UTC(y, m, 0)).getUTCDate()
    days_in_month = JsDate(date_utc(year, month, 0))._parts()[2]
    return day <= days_in_month


def parse_iso_date(value: str) -> int | None:
    """Parses an ISO 8601 date (`2024-01-31`) to UTC milliseconds."""

    match = _DATE_STRING.fullmatch(trim(value))
    if not match:
        return None
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    if not _is_valid_calendar_date(year, month, day):
        return None
    return date_utc(year, month - 1, day)


def parse_iso_datetime(value: str) -> int | None:
    """
    Parses an ISO 8601 datetime (`2024-01-31T10:00:00Z`) to milliseconds.

    A datetime without an offset is read as UTC.
    """

    text = trim(value)
    match = _DATETIME_STRING.fullmatch(text)
    if not match:
        return None
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    hours, minutes = int(match[4]), int(match[5])
    seconds = int(match[7]) if match[7] else 0
    if not _is_valid_calendar_date(year, month, day) or hours > 23 or minutes > 59 or seconds > 59:
        return None
    fraction = match[8]
    ms = int((fraction[1:] + "00")[:3]) if fraction else 0
    # the date of an ISO datetime string is not shifted like Date.UTC does
    time = days_from_civil(year, month, day) * 86400000 + ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms
    offset = match[9]
    if offset and offset != "Z":
        sign = 1 if offset[0] == "+" else -1
        digits = offset[1:].replace(":", "")
        offset_hours, offset_minutes = int(digits[:2]), int(digits[2:])
        if offset_hours > 23 or offset_minutes > 59:
            return None
        time -= sign * (offset_hours * 60 + offset_minutes) * 60000
    if abs(time) > 8.64e15:
        return None
    return time


def to_number(value: Any, strict: bool = False) -> float | int | None:
    """Strict conversion to a finite number, or None."""

    if is_number(value):
        return value if is_finite_number(value) else None
    if strict:
        return None
    if isinstance(value, str):
        text = trim(value)
        if _NUMBER_STRING.fullmatch(text):
            parsed = float(text)
            return parsed if math.isfinite(parsed) else None
    return None


def is_integer(value: Any, strict: bool = False) -> bool:
    if is_number(value):
        return is_integer_number(value)
    if strict:
        return False
    return isinstance(value, str) and _INTEGER_STRING.fullmatch(trim(value)) is not None


def to_boolean(value: Any, strict: bool = False) -> bool | None:
    if isinstance(value, bool):
        return value
    if strict or not isinstance(value, str):
        return None
    text = trim(value).lower()
    if text == "true":
        return True
    if text == "false":
        return False
    return None


def to_time(value: Any) -> int | None:
    """A date or datetime as milliseconds, or None."""

    if is_valid_date(value):
        return value.time
    if not isinstance(value, str):
        return None
    time = parse_iso_date(value)
    return time if time is not None else parse_iso_datetime(value)


def is_of_type(value: Any, value_type: str, strict: bool = False) -> bool:
    if value_type == "string":
        if strict:
            return isinstance(value, str)
        return isinstance(value, (str, bool)) or is_number(value)
    if value_type == "integer":
        return is_integer(value, strict)
    if value_type == "number":
        return to_number(value, strict) is not None
    if value_type == "boolean":
        return to_boolean(value, strict) is not None
    if value_type == "date":
        if is_valid_date(value):
            return True
        return isinstance(value, str) and parse_iso_date(value) is not None
    if value_type == "datetime":
        if is_valid_date(value):
            return True
        return isinstance(value, str) and parse_iso_datetime(value) is not None
    return False


def to_finding_value(value: Any) -> Any:
    """The value as it appears in a finding (dates become ISO strings)."""

    if is_valid_date(value):
        iso = value.to_iso_string()
        return iso[:10] if iso.endswith("T00:00:00.000Z") else iso
    return value


def format_value(value: Any) -> str:
    """The value as it is written in a message: strings quoted, numbers bare."""

    if value is UNDEFINED:
        return "(missing)"
    finding_value = to_finding_value(value)
    if isinstance(finding_value, str):
        return stringify(finding_value)
    if is_object(finding_value):
        text = stringify(finding_value)
        return f"{utf16_slice(text, 77)}..." if utf16_length(text) > 80 else text
    return to_string(finding_value)


def format_arg(value: Any) -> str:
    """A plain argument (bound, allowed value) as written in a message."""

    if isinstance(value, str):
        return value
    return format_value(value)


def value_key(value: Any, case_insensitive: bool = False) -> str:
    """
    A key for sets of values (`unique`, `exists_in`), so that 1, "1" and "1.0"
    are the same value while "007" stays distinct from 7.
    """

    if is_valid_date(value):
        return f"d:{to_string(value.time)}"
    if isinstance(value, bool):
        return f"b:{to_string(value)}"
    if is_number(value):
        return f"n:{to_string(value)}"
    if isinstance(value, str):
        text = trim(value)
        if _CANONICAL_NUMBER_STRING.fullmatch(text) or _TRAILING_ZERO_NUMBER.fullmatch(text):
            parsed = float(text)
            if math.isfinite(parsed):
                return f"n:{to_string(parsed)}"
        return f"s:{text.lower() if case_insensitive else text}"
    text = stringify(value)
    return f"j:{'undefined' if text is None else text}"


def _text(value: Any) -> str:
    return trim(value) if isinstance(value, str) else to_string(value)


def values_equal(left: Any, right: Any, case_insensitive: bool = False) -> bool:
    left_number = to_number(left)
    right_number = to_number(right)
    if left_number is not None and right_number is not None:
        return left_number == right_number
    left_time = to_time(left)
    right_time = to_time(right)
    if left_time is not None and right_time is not None:
        return left_time == right_time
    left_boolean = to_boolean(left)
    right_boolean = to_boolean(right)
    if left_boolean is not None and right_boolean is not None:
        return left_boolean == right_boolean
    left_text = _text(left)
    right_text = _text(right)
    if case_insensitive:
        return left_text.lower() == right_text.lower()
    return left_text == right_text


def compare_values(left: Any, right: Any) -> float | None:
    """
    Orders two values: numbers numerically, dates by time, anything else as
    strings. Returns None when the values cannot be ordered together.
    """

    left_number = to_number(left)
    right_number = to_number(right)
    if left_number is not None and right_number is not None:
        return left_number - right_number
    left_time = to_time(left)
    right_time = to_time(right)
    if left_time is not None and right_time is not None:
        return left_time - right_time
    if (left_number is None) != (right_number is None) or (left_time is None) != (right_time is None):
        # one side is a number or a date and the other is not
        return None
    if is_object(left) or is_object(right):
        return None
    left_text = _text(left)
    right_text = _text(right)
    if left_text == right_text:
        return 0
    return -1 if string_less_than(left_text, right_text) else 1


def apply_compare_op(left: Any, op: str, right: Any) -> bool:
    if op == "==":
        return values_equal(left, right)
    if op == "!=":
        return not values_equal(left, right)
    order = compare_values(left, right)
    if order is None or (isinstance(order, float) and math.isnan(order)):
        return False
    if op == "<":
        return order < 0
    if op == "<=":
        return order <= 0
    if op == ">":
        return order > 0
    if op == ">=":
        return order >= 0
    return False


def get_length(value: Any) -> int:
    """String length in code points, or the item count of a JSON array."""

    if isinstance(value, list):
        return len(value)
    text = value if isinstance(value, str) else to_string(to_finding_value(value))
    return len(text)
