"""Number, date and regular expression handling."""

import math

import pytest
from nextmv.input_validation._compile import compile_validation
from nextmv.input_validation._js import JsDate, date_utc, number_to_string, stringify, to_plain
from nextmv.input_validation._readers import excel_serial_to_date, is_date_format_code
from nextmv.input_validation._regex import (
    RegexSyntaxError,
    compile_pattern,
    get_regex_unsupported_reason,
    to_code_units,
)
from nextmv.input_validation._values import (
    compare_values,
    format_value,
    is_of_type,
    parse_iso_date,
    value_key,
    values_equal,
)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (200, "200"),
        (200.0, "200"),
        (-0.0, "0"),
        (90.00200000000001, "90.00200000000001"),
        (0.1 + 0.2, "0.30000000000000004"),
        (1e21, "1e+21"),
        (1e20, "100000000000000000000"),
        (1e-7, "1e-7"),
        (0.000001, "0.000001"),
        (1.5e-10, "1.5e-10"),
        (123e300, "1.23e+302"),
        (2**60, "1152921504606847000"),
        (math.inf, "Infinity"),
        (math.nan, "NaN"),
    ],
)
def test_number_to_string_matches_javascript(value, text):
    assert number_to_string(value) == text


def test_stringify_matches_json_stringify():
    assert stringify({"b": [1.0, None, True], "1": "é\n", "a": JsDate(0)}) == (
        '{"1":"é\\n","b":[1,null,true],"a":"1970-01-01T00:00:00.000Z"}'
    )
    assert stringify(math.nan) == "null"


def test_to_plain_is_the_json_round_trip():
    assert to_plain({"a": 1.0, "b": [JsDate(date_utc(2024, 0, 2)), 2.5], "c": math.inf}) == {
        "a": 1,
        "b": ["2024-01-02T00:00:00.000Z", 2.5],
        "c": None,
    }


def test_dates_in_messages_and_values():
    assert format_value(JsDate(date_utc(2026, 11, 1))) == '"2026-12-01"'
    assert format_value(JsDate(date_utc(2026, 11, 1, 9))) == '"2026-12-01T09:00:00.000Z"'
    # like the reference: the first 10 characters of an extended-year ISO string
    assert format_value(JsDate(-62198755200000)) == '"-000001-01"'
    assert format_value(JsDate(math.nan)) == "null"


def test_strict_number_conversion():
    assert is_of_type("42", "integer")
    assert is_of_type(" 42.00 ", "integer")
    assert not is_of_type("4e1", "integer")
    assert is_of_type("4e1", "number")
    assert is_of_type(".5", "number")
    assert not is_of_type("1_000", "number")
    assert not is_of_type("\u0663", "number")
    assert not is_of_type("1e999", "number")
    assert not is_of_type("NaN", "number")
    assert not is_of_type(True, "number")
    assert is_of_type(True, "string")
    assert not is_of_type(1, "string", strict=True)


def test_iso_dates():
    assert parse_iso_date("2024-02-29") == date_utc(2024, 1, 29)
    assert parse_iso_date("2023-02-29") is None
    assert parse_iso_date("2024-13-01") is None
    assert is_of_type("2024-01-31T23:59:59Z", "datetime")
    assert not is_of_type("2024-01-31T24:00", "datetime")
    assert not is_of_type("2024-01-31T10:00", "date")


def test_equality_and_order():
    assert values_equal("1.0", 1)
    assert values_equal("2024-01-01", JsDate(date_utc(2024, 0, 1)))
    assert values_equal("TRUE", True)
    assert values_equal("Ab", "ab", case_insensitive=True)
    assert compare_values("10", 9) > 0
    assert compare_values("b", "a") > 0
    assert compare_values("x", 1) is None
    assert compare_values({"a": 1}, "x") is None


def test_value_keys():
    assert value_key(1) == value_key("1") == value_key("1.0") == value_key(" 1.00 ")
    assert value_key("007") != value_key(7)
    assert value_key("A", case_insensitive=True) == value_key("a", case_insensitive=True)
    assert value_key(True) != value_key("true")


def test_excel_dates():
    assert is_date_format_code("yyyy-mm-dd")
    assert is_date_format_code("[h]:mm:ss")
    assert not is_date_format_code("0.00")
    assert not is_date_format_code('"days" 0')
    assert not is_date_format_code("[Red]0.00")
    assert not is_date_format_code("0.00E+00")
    assert excel_serial_to_date(45292).to_iso_string() == "2024-01-01T00:00:00.000Z"
    assert excel_serial_to_date(45292.375).to_iso_string() == "2024-01-01T09:00:00.000Z"
    assert excel_serial_to_date(1).to_iso_string() == "1900-01-01T00:00:00.000Z"
    assert excel_serial_to_date(60).to_iso_string() == "1900-03-01T00:00:00.000Z"
    assert excel_serial_to_date(61).to_iso_string() == "1900-03-01T00:00:00.000Z"
    assert excel_serial_to_date(0, is_1904=True).to_iso_string() == "1904-01-01T00:00:00.000Z"


def test_regex_safety_mirrors_the_supported_subset():
    assert get_regex_unsupported_reason("^(?=a)") == "a lookahead"
    assert get_regex_unsupported_reason("(?!a)") == "a lookahead"
    assert get_regex_unsupported_reason("(?<=a)b") == "a lookbehind"
    assert get_regex_unsupported_reason("(?<!a)b") == "a lookbehind"
    assert get_regex_unsupported_reason("(a)\\1") == "a backreference"
    assert get_regex_unsupported_reason("(?<n>a)\\k<n>") == "a backreference"
    assert get_regex_unsupported_reason("[\\1(?=]") is None
    assert get_regex_unsupported_reason("[](?=)]") is None
    assert get_regex_unsupported_reason("^v-[0-9]+$") is None


@pytest.mark.parametrize(
    ("pattern", "matches", "no_match"),
    [
        ("^v-[0-9]+$", ["v-1"], ["v-1\n", "v-x"]),
        ("^a.c$", ["abc"], ["a\nc", "a\rc", "a c"]),
        ("^\\d+$", ["123"], ["\u0661\u0662"]),
        ("^\\w+$", ["a_1"], ["\u00e9"]),
        ("^\\s$", [" ", "\u3000", "\ufeff"], ["x"]),
        ("^\\e$", ["e"], ["\\e"]),
        ("^a{,2}$", ["a{,2}"], ["aa"]),
        ("^(?<year>\\d{4})$", ["2024"], ["24"]),
        ("[]", [], ["a"]),
        ("^[^]$", ["\n"], [""]),
        ("^\\x41\\u0042$", ["AB"], ["ab"]),
        ("^[\\b]$", ["\x08"], ["b"]),
        # JavaScript patterns work on UTF-16 code units
        ("^.{2}$", ["\U0001f600"], ["\U0001f600x"]),
        # a backreference to a group that did not take part matches empty
        ("^(a)?b\\1$", ["b", "aba"], ["ab"]),
        # without such a group, "\\1" is an octal escape
        ("^[]?\\1$", ["\x01"], ["1"]),
    ],
)
def test_patterns_have_javascript_semantics(pattern, matches, no_match):
    regex = compile_pattern(pattern)
    for text in matches:
        assert regex.search(to_code_units(text)), text
    for text in no_match:
        assert not regex.search(to_code_units(text)), text


@pytest.mark.parametrize("pattern", ["(?i)a", "(?P<x>a)", "a*+", "a++", "(", "[a", "a{2}{3}", "\\"])
def test_patterns_javascript_rejects_are_rejected(pattern):
    with pytest.raises(RegexSyntaxError):
        compile_pattern(pattern)


def test_invalid_pattern_is_a_warning():
    compiled = compile_validation({"rules": [{"name": "p", "path": ".x", "pattern": "(?i)a"}]})
    assert compiled.config_findings[0]["message"] == '"pattern" is not a valid regular expression'
