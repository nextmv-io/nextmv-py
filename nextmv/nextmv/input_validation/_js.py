"""
JavaScript value semantics used by the validation engine.

The rule language has implementations in more than one language that must
produce identical findings. Values follow JSON and JavaScript semantics, so
this module provides the parts of JavaScript the engine depends on: `undefined` versus `null`, number
to string conversion, `JSON.stringify`, `String()`, `trim()`, property order
of objects and `Math.round`. Dates are values of `LocalDateTime` and are
written as their text.
"""

import json
import math
import re
from typing import Any

from nextmv.input_validation._dates import LocalDateTime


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
    """`typeof value === "object"` (includes null and arrays)."""

    return value is None or isinstance(value, (dict, list))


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
    if isinstance(value, LocalDateTime):
        return value.text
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
    if isinstance(value, LocalDateTime):
        return _quote(value.text)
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
    Python data: dates become their text, integral floats become ints,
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
    if isinstance(value, LocalDateTime):
        return value.text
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
