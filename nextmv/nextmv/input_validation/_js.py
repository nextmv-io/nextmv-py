"""
JavaScript value semantics used by the validation engine.

The rule language is defined by a reference implementation that runs on
JavaScript values. To produce identical findings, this module mirrors the
parts of JavaScript the engine depends on: `undefined` versus `null`, number
to string conversion, `JSON.stringify`, `String()`, `trim()`, property order
of objects, `Math.round` and `Date` values.
"""

import json
import math
import re
from typing import Any


class _Undefined:
    """The JavaScript `undefined` value (a missing key or cell)."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNDEFINED"

    def __bool__(self) -> bool:
        return False


UNDEFINED: Any = _Undefined()
"""Sentinel for the JavaScript `undefined` value."""

MAX_SAFE_INTEGER = 2**53

# Properties every JavaScript object inherits from Object.prototype. `key in
# object` and `object[key]` see them, so a lookup by such a name behaves
# differently from a lookup by an unknown name.
OBJECT_PROTOTYPE_KEYS = frozenset(
    [
        "constructor",
        "__defineGetter__",
        "__defineSetter__",
        "hasOwnProperty",
        "__lookupGetter__",
        "__lookupSetter__",
        "isPrototypeOf",
        "propertyIsEnumerable",
        "toString",
        "valueOf",
        "__proto__",
        "toLocaleString",
    ]
)

# Characters removed by String.prototype.trim (WhiteSpace and LineTerminator).
JS_WHITESPACE = (
    "\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def trim(text: str) -> str:
    """`String.prototype.trim`."""

    return text.strip(JS_WHITESPACE)


def is_number(value: Any) -> bool:
    """`typeof value === "number"` (Python bools are not numbers here)."""

    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_finite_number(value: Any) -> bool:
    """`typeof value === "number" && Number.isFinite(value)`."""

    return is_number(value) and (isinstance(value, int) or math.isfinite(value))


def is_integer_number(value: Any) -> bool:
    """`Number.isInteger(value)`."""

    if not is_number(value):
        return False
    if isinstance(value, int):
        return True
    return math.isfinite(value) and value.is_integer()


def is_record(value: Any) -> bool:
    """A plain object (not null, not an array)."""

    return isinstance(value, dict)


def is_object(value: Any) -> bool:
    """`typeof value === "object"` (includes null, arrays and dates)."""

    return value is None or isinstance(value, (dict, list, JsDate))


def truthy(value: Any) -> bool:
    """JavaScript truthiness."""

    if value is UNDEFINED or value is None or value is False:
        return False
    if is_number(value):
        return not (value == 0 or (isinstance(value, float) and math.isnan(value)))
    if isinstance(value, str):
        return value != ""
    return True


def to_js_number(value: int | float) -> float | int:
    """Rounds Python integers the way a JavaScript number would hold them."""

    if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= MAX_SAFE_INTEGER:
        try:
            return float(value)
        except OverflowError:
            return math.inf if value > 0 else -math.inf
    return value


def js_round(value: float) -> int | float:
    """`Math.round` (halves round up, towards positive infinity)."""

    if not math.isfinite(value):
        return value
    floor = math.floor(value)
    return floor + 1 if value - floor >= 0.5 else floor


def number_to_string(value: int | float) -> str:  # noqa: C901
    """`String(number)`, e.g. `200` for 200.0 and `1e+21` for 1e21."""

    if isinstance(value, int):
        if abs(value) < MAX_SAFE_INTEGER:
            return str(value)
        value = to_js_number(value)
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    text = repr(abs(value))
    exponent = 0
    if "e" in text:
        text, exp_text = text.split("e")
        exponent = int(exp_text)
    if "." in text:
        integer_part, fraction_part = text.split(".")
    else:
        integer_part, fraction_part = text, ""
    digits = integer_part + fraction_part
    exponent -= len(fraction_part)
    digits = digits.lstrip("0")
    stripped = digits.rstrip("0")
    exponent += len(digits) - len(stripped)
    digits = stripped
    k = len(digits)
    n = k + exponent
    if k <= n <= 21:
        result = digits + "0" * (n - k)
    elif 0 < n <= 21:
        result = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        result = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        exp_sign = "+" if e >= 0 else "-"
        mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
        result = f"{mantissa}e{exp_sign}{abs(e)}"
    return sign + result


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

MS_PER_DAY = 86400000
_MAX_TIME = 8.64e15
_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def days_from_civil(year: int, month: int, day: int) -> int:
    """Days since 1970-01-01 for a proleptic Gregorian date."""

    year -= month <= 2
    era = (year if year >= 0 else year - 399) // 400
    yoe = year - era * 400
    doy = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def civil_from_days(days: int) -> tuple[int, int, int]:
    """(year, month, day) for days since 1970-01-01."""

    days += 719468
    era = (days if days >= 0 else days - 146096) // 146097
    doe = days - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    year = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + 3 if mp < 10 else mp - 9
    return year + (month <= 2), month, day


def date_utc(year: int, month_index: int, day: int, hours: int = 0, minutes: int = 0, seconds: int = 0, ms: int = 0):
    """`Date.UTC(...)`, including its mapping of years 0-99 to 1900-1999."""

    if 0 <= year <= 99:
        year += 1900
    year += month_index // 12
    month_index %= 12
    days = days_from_civil(year, month_index + 1, 1) + day - 1
    return days * MS_PER_DAY + ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


class JsDate:
    """
    A JavaScript `Date`: milliseconds since the epoch (UTC), or NaN.

    Parameters
    ----------
    time : float
        Milliseconds since 1970-01-01T00:00:00Z.
    """

    __slots__ = ("time",)

    def __init__(self, time: float):
        if not math.isfinite(time) or abs(time) > _MAX_TIME:
            self.time: float = math.nan
        else:
            # Date values are whole milliseconds (TimeClip)
            self.time = int(time) if time >= 0 else -int(-time)

    def is_valid(self) -> bool:
        """Whether the date holds a time (`!isNaN(date.getTime())`)."""

        return not (isinstance(self.time, float) and math.isnan(self.time))

    def _parts(self) -> tuple[int, int, int, int, int, int, int, int]:
        time = int(self.time)
        days, ms_in_day = divmod(time, MS_PER_DAY)
        year, month, day = civil_from_days(days)
        hours, rest = divmod(ms_in_day, 3600000)
        minutes, rest = divmod(rest, 60000)
        seconds, ms = divmod(rest, 1000)
        weekday = (days + 4) % 7
        return year, month, day, hours, minutes, seconds, ms, weekday

    def to_iso_string(self) -> str:
        """`Date.prototype.toISOString` (the date must be valid)."""

        year, month, day, hours, minutes, seconds, ms, _ = self._parts()
        if 0 <= year <= 9999:
            year_text = f"{year:04d}"
        else:
            year_text = ("+" if year > 0 else "-") + f"{abs(year):06d}"
        return f"{year_text}-{month:02d}-{day:02d}T{hours:02d}:{minutes:02d}:{seconds:02d}.{ms:03d}Z"

    def to_string(self) -> str:
        """`Date.prototype.toString`, written for the UTC time zone."""

        if not self.is_valid():
            return "Invalid Date"
        year, month, day, hours, minutes, seconds, _, weekday = self._parts()
        year_text = f"{year:04d}" if year >= 0 else f"-{abs(year):06d}"
        return (
            f"{_WEEKDAYS[weekday]} {_MONTHS[month - 1]} {day:02d} {year_text} "
            f"{hours:02d}:{minutes:02d}:{seconds:02d} GMT+0000 (Coordinated Universal Time)"
        )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, JsDate) and self.time == other.time

    def __hash__(self) -> int:
        return hash(("JsDate", self.time))

    def __repr__(self) -> str:
        return f"JsDate({self.to_iso_string() if self.is_valid() else 'Invalid Date'})"


# ---------------------------------------------------------------------------
# Objects, String() and JSON.stringify
# ---------------------------------------------------------------------------


def _is_array_index(key: str) -> bool:
    if key == "0":
        return True
    if not key or key[0] not in "123456789" or not key.isascii() or not key.isdigit():
        return False
    return int(key) < 2**32 - 1


def keys(obj: dict) -> list[str]:
    """`Object.keys(obj)`: integer-like keys ascending, then the others in order."""

    index_keys = []
    other_keys = []
    for key in obj:
        if isinstance(key, str) and _is_array_index(key):
            index_keys.append(key)
        else:
            other_keys.append(key)
    if not index_keys:
        return other_keys
    index_keys.sort(key=int)
    return index_keys + other_keys


def to_string(value: Any) -> str:
    """`String(value)`."""

    if value is UNDEFINED:
        return "undefined"
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if is_number(value):
        return number_to_string(value)
    if isinstance(value, str):
        return value
    if isinstance(value, JsDate):
        return value.to_string()
    if isinstance(value, list):
        return ",".join("" if item is None or item is UNDEFINED else to_string(item) for item in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _quote(text: str) -> str:
    quoted = json.dumps(text, ensure_ascii=False)
    # JSON.stringify writes lone surrogates as escapes
    return _LONE_SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", quoted)


def stringify(value: Any, indent: int | None = None, _level: int = 0) -> str | None:  # noqa: C901
    """
    `JSON.stringify(value, null, indent)`; None where JavaScript returns
    undefined.
    """

    if value is UNDEFINED:
        return None
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if is_number(value):
        if isinstance(value, float) and not math.isfinite(value):
            return "null"
        return number_to_string(value)
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, JsDate):
        return _quote(value.to_iso_string()) if value.is_valid() else "null"
    if isinstance(value, (list, tuple, dict)):
        parts = []
        if isinstance(value, dict):
            separator = ": " if indent else ":"
            for key in keys(value):
                text = stringify(value[key], indent, _level + 1)
                if text is not None:
                    parts.append(_quote(str(key)) + separator + text)
            start, end = "{", "}"
        else:
            for item in value:
                text = stringify(item, indent, _level + 1)
                parts.append("null" if text is None else text)
            start, end = "[", "]"
        if not parts:
            return start + end
        if not indent:
            return start + ",".join(parts) + end
        inner = "\n" + " " * (indent * (_level + 1))
        return start + inner + ("," + inner).join(parts) + "\n" + " " * (indent * _level) + end
    return None


def stringify_text(value: Any) -> str:
    """`${JSON.stringify(value)}` inside a template string."""

    text = stringify(value)
    return "undefined" if text is None else text


def to_plain(value: Any) -> Any:
    """
    The value after a `JSON.parse(JSON.stringify(value))` round trip, as
    Python data: dates become ISO strings, integral floats become ints,
    undefined object values are dropped and object keys are in JavaScript
    order.
    """

    if value is UNDEFINED:
        return None
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if is_number(value):
        if isinstance(value, float):
            if not math.isfinite(value):
                return None
            if value.is_integer() and abs(value) < MAX_SAFE_INTEGER:
                return int(value)
        return value
    if isinstance(value, JsDate):
        return value.to_iso_string() if value.is_valid() else None
    if isinstance(value, (list, tuple)):
        return [to_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: to_plain(value[key]) for key in keys(value) if value[key] is not UNDEFINED}
    return value


# ---------------------------------------------------------------------------
# UTF-16 helpers (JavaScript strings are sequences of UTF-16 code units)
# ---------------------------------------------------------------------------


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-be", "surrogatepass")


def utf16_length(text: str) -> int:
    """`text.length`."""

    if text.isascii():
        return len(text)
    return len(_utf16(text)) // 2


def utf16_slice(text: str, end: int) -> str:
    """`text.slice(0, end)`."""

    if text.isascii():
        return text[:end]
    return _utf16(text)[: end * 2].decode("utf-16-be", "surrogatepass")


def string_less_than(left: str, right: str) -> bool:
    """`left < right` (compares UTF-16 code units)."""

    if left.isascii() and right.isascii():
        return left < right
    return _utf16(left) < _utf16(right)
