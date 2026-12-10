"""Number, date and regular expression handling."""

import math

import pytest
from nextmv.input_validation._compile import compile_validation
from nextmv.input_validation._dates import LocalDateTime, get_zone
from nextmv.input_validation._js import number_to_string, stringify, to_plain
from nextmv.input_validation._readers import excel_serial_to_date, is_date_format_code
from nextmv.input_validation._regex import PatternError, compile_pattern
from nextmv.input_validation._values import (
    compare_values,
    format_value,
    is_of_type,
    parse_iso_date,
    to_time,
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
    assert stringify({"b": [1.0, None, True], "1": "é\n", "a": LocalDateTime(2026, 12, 1, 9)}) == (
        '{"1":"é\\n","b":[1,null,true],"a":"2026-12-01T09:00"}'
    )
    assert stringify(math.nan) == "null"


def test_to_plain_is_the_json_round_trip():
    assert to_plain({"a": 1.0, "b": [LocalDateTime(2024, 1, 2), 2.5], "c": math.inf}) == {
        "a": 1,
        "b": ["2024-01-02", 2.5],
        "c": None,
    }


def test_native_dates_are_written_without_zone():
    assert format_value(LocalDateTime(2026, 12, 1)) == '"2026-12-01"'
    assert format_value(LocalDateTime(2026, 12, 1, 9)) == '"2026-12-01T09:00"'
    assert format_value(LocalDateTime(2026, 12, 1, 9, 5, 7)) == '"2026-12-01T09:05:07"'
    assert format_value(LocalDateTime(2026, 12, 1, 9, 5, 0, 120_000_000)) == '"2026-12-01T09:05:00.12"'
    # strings are written as they are, also when they are dates
    assert format_value("2026-12-01 09:00:00.000+01:00") == '"2026-12-01 09:00:00.000+01:00"'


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


@pytest.mark.parametrize(
    "text",
    [
        "2024-02-29",
        "2024-01-31T23:59:59Z",
        "2024-01-31 10:00",
        "2024-01-31T10:00:00.123456789+05:30",
        "0001-01-01",
        "9999-12-31T23:59:59.9-23:59",
    ],
)
def test_accepted_dates(text):
    assert is_of_type(text, "date") or is_of_type(text, "datetime")


@pytest.mark.parametrize(
    "text",
    [
        "2023-02-29",
        "2024-02-30",
        "2024-13-01",
        "0000-01-01",
        "0050-1-1",
        "24-01-31",
        "+002024-01-31",
        "-000001-01-01",
        "2024-01-31T24:00",
        "2024-01-31T10:60",
        "2024-01-31T10:00:60",
        "2024-01-31T10:00+0100",
        "2024-01-31T10:00+01",
        "2024-01-31T10:00:00.1234567890Z",
        "2024-01-31t10:00z",
        "2024-01-31T10",
        "01/31/2024",
        "31.01.2024",
        "Jan 31 2024",
        "2024-01-31T10:00:00 GMT",
    ],
)
def test_rejected_dates(text):
    assert not is_of_type(text, "date")
    assert not is_of_type(text, "datetime")


def test_dates_and_datetimes_are_distinct_types():
    assert is_of_type("2024-01-31", "date")
    assert not is_of_type("2024-01-31", "datetime")
    assert is_of_type("2024-01-31T10:00", "datetime")
    assert not is_of_type("2024-01-31T10:00", "date")
    assert is_of_type(LocalDateTime(2024, 1, 31, 10), "date")
    assert is_of_type(LocalDateTime(2024, 1, 31), "datetime")
    assert parse_iso_date("0050-01-01").year == 50


NS = 1_000_000_000
BERLIN = get_zone("Europe/Berlin")


def utc(text):
    return to_time(text + "Z")


def test_local_times_are_read_in_the_zone():
    assert to_time("2026-07-01T12:00") == utc("2026-07-01T12:00")
    assert to_time("2026-07-01T12:00", BERLIN) == utc("2026-07-01T10:00")
    assert to_time("2026-01-01", BERLIN) == utc("2025-12-31T23:00")
    # an offset wins over the zone
    assert to_time("2026-07-01T12:00+05:00", BERLIN) == utc("2026-07-01T07:00")
    assert to_time(LocalDateTime(2026, 1, 1, 9), BERLIN) == utc("2026-01-01T08:00")
    assert to_time("2026-07-01T12:00:00.000000001Z") == utc("2026-07-01T12:00") + 1


def test_dst_resolution_is_compatible():
    # 2026-03-29 02:30 does not exist in Berlin: the offset before the gap (+01:00) is used
    assert to_time("2026-03-29T02:30", BERLIN) == utc("2026-03-29T01:30")
    assert to_time("2026-03-29T02:30", BERLIN) == to_time("2026-03-29T03:30", BERLIN)
    # 2026-10-25 02:30 exists twice: the earlier one (+02:00) is used
    assert to_time("2026-10-25T02:30", BERLIN) == utc("2026-10-25T00:30")


def test_equality_and_order():
    assert values_equal("1.0", 1)
    assert values_equal("2024-01-01", LocalDateTime(2024, 1, 1))
    assert values_equal("2024-01-01T01:00+01:00", "2024-01-01")
    assert not values_equal("2024-01-01T01:00+01:00", "2024-01-01", zone=BERLIN)
    assert values_equal("2024-01-01T00:00+01:00", "2024-01-01", zone=BERLIN)
    assert values_equal("TRUE", True)
    assert values_equal("Ab", "ab", case_insensitive=True)
    assert compare_values("10", 9) > 0
    assert compare_values("b", "a") > 0
    assert compare_values("x", 1) is None
    assert compare_values({"a": 1}, "x") is None
    assert compare_values("2026-07-01T12:00", "2026-07-01T11:00Z", BERLIN) < 0


def test_value_keys():
    assert value_key(1) == value_key("1") == value_key("1.0") == value_key(" 1.00 ")
    assert value_key("007") != value_key(7)
    assert value_key("A", case_insensitive=True) == value_key("a", case_insensitive=True)
    assert value_key(True) != value_key("true")
    assert value_key(LocalDateTime(2024, 1, 1)) != value_key(LocalDateTime(2024, 1, 1), zone=BERLIN)


def test_excel_dates():
    assert is_date_format_code("yyyy-mm-dd")
    assert is_date_format_code("[h]:mm:ss")
    assert not is_date_format_code("0.00")
    assert not is_date_format_code('"days" 0')
    assert not is_date_format_code("[Red]0.00")
    assert not is_date_format_code("0.00E+00")
    assert excel_serial_to_date(45292).text == "2024-01-01"
    assert excel_serial_to_date(45292.375).text == "2024-01-01T09:00"
    assert excel_serial_to_date(45292.3750115741).text == "2024-01-01T09:00:01"
    assert excel_serial_to_date(1).text == "1900-01-01"
    assert excel_serial_to_date(60).text == "1900-03-01"
    assert excel_serial_to_date(61).text == "1900-03-01"
    assert excel_serial_to_date(0, is_1904=True).text == "1904-01-01"
    # outside the years 1-9999 a serial is not a date
    assert excel_serial_to_date(3e6) is None
    assert excel_serial_to_date(-1e6) is None


@pytest.mark.parametrize(
    ("pattern", "matches", "no_match"),
    [
        ("^v-[0-9]+$", ["v-1"], ["v-1\n", "v-x"]),
        ("^a.c$", ["abc", "a\U0001f600c"], ["a\nc", "a\rc", "a\u2028c"]),
        ("^\\d+$", ["123"], ["\u0661\u0662"]),
        ("^\\w+$", ["a_1"], ["\u00e9"]),
        ("^\\s$", [" ", "\u3000", "\ufeff", "\t"], ["x", "\u0085"]),
        ("^[\\S]$", ["x", "\u0085"], ["\u3000"]),
        ("^[^\\Sa]$", ["\u3000"], ["a", "x"]),
        ("^\\S$", ["\u0085"], ["\u3000"]),
        # code points: an emoji is one character
        ("^.{2}$", ["\U0001f600x"], ["\U0001f600"]),
        ("^[\U0001f600-\U0001f64f]$", ["\U0001f601"], ["x"]),
        ("^(?:ab|c)+?$", ["abc", "c"], ["a"]),
        ("^a{2,3}$", ["aa", "aaa"], ["a", "aaaa"]),
        ("^a{2,}b{1}$", ["aaab"], ["ab"]),
        ("^[a\\-z]$", ["-", "a"], ["b"]),
        ("^[-a]$", ["-"], ["b"]),
        ("^[\\[a]$", ["[", "a"], ["b"]),
        ("^\\.\\*\\+\\?\\(\\)\\[\\]\\{\\}\\|\\/\\-\\^\\$\\\\$", [".*+?()[]{}|/-^$\\"], ["x"]),
        ("^\\t\\n\\r$", ["\t\n\r"], ["tnr"]),
        ("x", ["axb"], ["y"]),
        ("$", [""], []),
        ("^$", [""], ["a"]),
        ("a|", ["b"], []),
    ],
)
def test_patterns_match_code_points(pattern, matches, no_match):
    regex = compile_pattern(pattern)
    for text in matches:
        assert regex.search(text), text
    for text in no_match:
        assert not regex.search(text), text


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        ("^(?=a)", 'uses a lookahead "(?=", which is not supported'),
        ("(?!a)", 'uses a lookahead "(?!", which is not supported'),
        ("(?<=a)b", 'uses a lookbehind "(?<=", which is not supported'),
        ("(?<!a)b", 'uses a lookbehind "(?<!", which is not supported'),
        ("(a)\\1", 'uses a backreference "\\1", which is not supported'),
        ("(a)\\k<n>", 'uses a backreference "\\k<n>", which is not supported'),
        ("(?<n>a)", 'uses a named group "(?<n>", which is not supported'),
        ("(?P<n>a)", 'uses a named group "(?P<n>", which is not supported'),
        ("(?i)a", 'uses an inline flag "(?i)", which is not supported'),
        ("(?i:a)", 'uses an inline flag "(?i:", which is not supported'),
        ("(?#c)", 'uses the group syntax "(?#", which is not supported'),
        ("\\bx", 'uses a word boundary "\\b", which is not supported'),
        ("x\\B", 'uses a word boundary "\\B", which is not supported'),
        ("\\p{L}", 'uses a Unicode property escape "\\p{L}", which is not supported'),
        ("\\x41", 'uses the escape "\\x41", which is not supported'),
        ("\\u0041", 'uses the escape "\\u0041", which is not supported'),
        ("\\e", 'uses the escape "\\e", which is not supported'),
        ("\\,", 'uses the escape "\\,", which is not supported'),
        ("\\0", 'uses the escape "\\0", which is not supported'),
        ("[\\b]", 'uses a word boundary "\\b", which is not supported'),
        ("[]", 'uses an empty class "[]", which is not supported'),
        ("[^]", 'uses an empty class "[^]", which is not supported'),
        ("a{,2}", 'uses the quantifier "{,2}", which is not supported'),
        ("*a", 'uses a quantifier without anything to repeat "*", which is not supported'),
        ("(+a)", 'uses a quantifier without anything to repeat "+", which is not supported'),
        ("a|?", 'uses a quantifier without anything to repeat "?", which is not supported'),
        ("^*", 'uses a quantifier without anything to repeat "*", which is not supported'),
        ("{2}", 'uses a quantifier without anything to repeat "{2}", which is not supported'),
        ("a**", 'uses a quantifier without anything to repeat "*", which is not supported'),
        ("a{2}{3}", 'uses a quantifier without anything to repeat "{3}", which is not supported'),
        ("a*+", 'uses a possessive quantifier "*+", which is not supported'),
        ("a{2}?+", 'uses a possessive quantifier "{2}?+", which is not supported'),
        ("a{", 'uses an unescaped "{", which is not supported'),
        ("a}", 'uses an unescaped "}", which is not supported'),
        ("a]", 'uses an unescaped "]", which is not supported'),
        ("[[]", 'uses an unescaped "[" inside a class, which is not supported; write \\['),
        ("[a[]", 'uses an unescaped "[" inside a class, which is not supported; write \\['),
        ("[[:alpha:]]", 'uses an unescaped "[" inside a class, which is not supported; write \\['),
        ("(a", 'is not a valid regular expression: missing ")"'),
        ("a)", 'is not a valid regular expression: unmatched ")"'),
        ("[a", 'is not a valid regular expression: missing "]"'),
        ("a\\", 'is not a valid regular expression: "\\" at the end'),
        ("a{3,2}", 'is not a valid regular expression: numbers out of order in "{3,2}"'),
        ("[z-a]", 'is not a valid regular expression: range out of order in "z-a"'),
        ("[\\d-z]", 'is not a valid regular expression: a range cannot use "\\d"'),
        ("a" * 257, "is longer than 256 characters"),
    ],
)
def test_patterns_outside_the_subset_are_rejected(pattern, message):
    with pytest.raises(PatternError) as error:
        compile_pattern(pattern)
    assert str(error.value) == message


def test_a_rejected_pattern_is_a_config_finding():
    compiled = compile_validation({"rules": [{"name": "p", "path": ".x", "pattern": "(?i)a"}]})
    assert compiled.config_findings[0]["message"] == '"pattern" uses an inline flag "(?i)", which is not supported'
    assert compiled.skipped_rules[0].name == "p"
