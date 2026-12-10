"""Time zones, delimiters, duplicate headers, plain lookups, summary counts and config checks."""

import datetime
import pathlib

import openpyxl
import pytest
from nextmv.input_validation import _dates, format_report, validate_document, validate_files
from nextmv.input_validation._in_memory import run_in_memory
from nextmv.input_validation._runner import normalize_config


def messages(report):
    findings = report["findings"] if isinstance(report, dict) else report.findings
    return [finding["message"] for finding in findings]


def table(rules, rows, **config):
    return run_in_memory({"sources": {"t": {"file": "in.csv"}}, "rules": rules, **config}, tables={"in.csv": rows})


# time zones


def test_local_values_are_read_in_utc_by_default():
    report = table(
        [{"name": "r", "in": "t", "column": "at", "range": {"max": "2026-07-01T12:00"}}],
        [["at"], ["2026-07-01T12:00"], ["2026-07-01T13:00+02:00"], ["2026-07-01T12:00:01"], ["2026-07-02"]],
    )
    assert messages(report) == [
        'value "2026-07-01T12:00:01" must be at most 2026-07-01T12:00',
        'value "2026-07-02" must be at most 2026-07-01T12:00',
    ]


def test_top_level_and_source_time_zones():
    rule = {"name": "r", "in": "t", "column": "at", "range": {"max": "2026-07-01T12:00Z"}}
    rows = [["at"], ["2026-07-01T13:00"]]
    assert table([rule], rows)["rules"][0]["failed"] == 1
    # 13:00 in Berlin is 11:00Z
    assert table([rule], rows, timezone="Europe/Berlin")["rules"][0]["failed"] == 0
    # the source zone overrides the top-level zone
    report = run_in_memory(
        {
            "timezone": "Europe/Berlin",
            "sources": {"t": {"file": "in.csv", "timezone": "UTC"}},
            "rules": [rule],
        },
        tables={"in.csv": rows},
    )
    assert report["rules"][0]["failed"] == 1


def test_bounds_without_offset_use_the_zone_of_the_source():
    report = run_in_memory(
        {
            "rules": [
                {
                    "name": "r",
                    "in": {"file": "in.csv", "timezone": "America/New_York"},
                    "column": "at",
                    "range": {"min": "2026-01-01", "max": "2026-01-01T23:59:59"},
                }
            ]
        },
        tables={"in.csv": [["at"], ["2026-01-01T04:59:59Z"], ["2026-01-01T05:00:00Z"], ["2026-01-02T04:59:59Z"]]},
    )
    assert messages(report) == ['value "2026-01-01T04:59:59Z" is out of range [2026-01-01, 2026-01-01T23:59:59]']


def test_json_paths_use_the_top_level_zone():
    report = run_in_memory(
        {"timezone": "Asia/Tokyo", "rules": [{"name": "r", "path": ".at[*]", "range": {"min": "2026-01-01"}}]},
        document={"at": ["2025-12-31T15:00:00Z", "2025-12-31T14:59:59Z"]},
    )
    assert messages(report) == ['value "2025-12-31T14:59:59Z" must be at least 2026-01-01']


def test_compare_and_where_compare_instants():
    report = run_in_memory(
        {
            "timezone": "Europe/Berlin",
            "sources": {"t": {"file": "in.csv"}},
            "rules": [
                {"name": "c", "in": "t", "compare": {"left": "start", "op": "<", "right": "end"}},
                {
                    "name": "w",
                    "in": "t",
                    "where": {"column": "start", "gte": "2026-07-01T10:00Z"},
                    "column": "end",
                    "required": True,
                },
            ],
        },
        tables={"in.csv": [["start", "end"], ["2026-07-01T12:00", "2026-07-01T10:30Z"], ["2026-07-01T11:59", ""]]},
    )
    # 12:00 in Berlin is 10:00Z, before 10:30Z; 11:59 in Berlin is 09:59Z
    assert messages(report) == []
    assert report["rules"][1]["checked"] == 1


def test_dst_gap_and_overlap():
    report = run_in_memory(
        {
            "timezone": "Europe/Berlin",
            "rules": [
                {"name": "gap", "path": ".gap", "compare": {"left": ".a", "op": "==", "right": ".b"}},
                {"name": "overlap", "path": ".overlap", "compare": {"left": ".a", "op": "==", "right": ".b"}},
            ],
        },
        document={
            "gap": {"a": "2026-03-29T02:30", "b": "2026-03-29T01:30Z"},
            "overlap": {"a": "2026-10-25T02:30", "b": "2026-10-25T00:30Z"},
        },
    )
    assert messages(report) == []
    assert [r["checked"] for r in report["rules"]] == [1, 1]


def test_invalid_time_zones_are_config_findings():
    report = run_in_memory(
        {
            "timezone": "Mars/Olympus",
            "sources": {"t": {"file": "in.csv", "timezone": "europe/berlin"}},
            "rules": [
                {"name": "a", "in": "t", "column": "x", "required": True},
                {"name": "b", "in": {"file": "in.csv", "timezone": 1}, "column": "x", "required": True},
                {"name": "c", "path": ".x", "required": True},
            ],
        },
        tables={"in.csv": [["x"], ["1"]]},
        document={"x": 1},
    )
    assert messages(report) == [
        'validation has an invalid timezone "Mars/Olympus"; using UTC',
        'source "t" has an invalid timezone "europe/berlin"',
        '"in" has an invalid timezone 1',
    ]
    assert [r.get("skipped", False) for r in report["rules"]] == [True, True, False]


def test_missing_time_zone_database_raises_a_clear_error(monkeypatch):
    _dates._zone_info.cache_clear()
    _dates.get_zone.cache_clear()
    monkeypatch.setattr(_dates, "_available_zones", lambda: frozenset())
    try:
        with pytest.raises(ImportError, match=r"nextmv\[validation\]"):
            validate_document({"timezone": "Europe/Berlin", "rules": []}, "{}")
        # UTC needs no database
        assert validate_document({"timezone": "UTC", "rules": []}, "{}").errors == 0
    finally:
        _dates._zone_info.cache_clear()
        _dates.get_zone.cache_clear()


def test_excel_dates_are_read_in_the_zone_of_the_source(tmp_path):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "s"
    sheet.append(["at"])
    for value in [
        datetime.datetime(2026, 7, 1, 12),
        datetime.datetime(2026, 7, 1, 12, 30, 5),
        datetime.date(2026, 7, 2),
    ]:
        sheet.append([value])
    sheet["A2"].number_format = "yyyy-mm-dd hh:mm"
    sheet["A3"].number_format = "yyyy-mm-dd hh:mm:ss"
    sheet["A4"].number_format = "yyyy-mm-dd"
    path = tmp_path / "in.xlsx"
    workbook.save(path)
    rules = {
        "sources": {"s": {"file": "in.xlsx", "sheet": "s", "timezone": "Europe/Berlin"}},
        "rules": [{"name": "r", "in": "s", "column": "at", "range": {"max": "2026-07-01T10:15:00Z"}}],
    }
    report = validate_files(rules, [("in.xlsx", path)])
    assert [(f["value"], f["message"]) for f in report.findings] == [
        ("2026-07-01T12:30:05", 'value "2026-07-01T12:30:05" must be at most 2026-07-01T10:15:00Z'),
        ("2026-07-02", 'value "2026-07-02" must be at most 2026-07-01T10:15:00Z'),
    ]


def test_yaml_dates_in_the_rules_are_written_back_as_text():
    berlin = datetime.timezone(datetime.timedelta(hours=1))
    assert normalize_config(
        {
            "a": datetime.date(2026, 1, 2),
            "b": datetime.datetime(2026, 1, 2, 3, 4, 5),
            "c": datetime.datetime(2026, 1, 2, 3, 4, 5, 120000, tzinfo=datetime.timezone.utc),
            "d": datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=berlin),
        }
    ) == {
        "a": "2026-01-02",
        "b": "2026-01-02T03:04:05",
        "c": "2026-01-02T03:04:05.12Z",
        "d": "2026-01-02T03:04:05+01:00",
    }


# tables


def _csv(tmp_path: pathlib.Path, name: str, text: str) -> tuple[str, pathlib.Path]:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return name, path


def test_duplicate_headers_are_ambiguous_but_positions_work(tmp_path):
    report = validate_files(
        {
            "sources": {"t": {"file": "in.csv"}},
            "rules": [
                {"name": "by-name", "in": "t", "column": "lon", "range": [0, 10]},
                {"name": "where", "in": "t", "where": {"column": "lon", "gt": 0}, "column": "id", "required": True},
                {"name": "by-position", "in": "t", "column": 3, "range": [0, 10]},
                {"name": "other", "in": "t", "column": "id", "required": True},
            ],
        },
        [_csv(tmp_path, "in.csv", "id,lon,lon,x,lon\na,1,20,,3\n")],
    )
    assert messages(report) == [
        'column "lon" is ambiguous: columns 2, 3 and 5 have this header; refer to it by position',
        'value "20" is out of range [0, 10]',
    ]
    assert [r.get("skipped", False) for r in report.rules] == [True, True, False, False]


def test_duplicate_headers_in_xlsx_use_column_letters(tmp_path):
    workbook = openpyxl.Workbook()
    workbook.active.append(["lon", "id", "lon"])
    path = tmp_path / "in.xlsx"
    workbook.save(path)
    report = validate_files(
        {"rules": [{"name": "r", "in": {"file": "in.xlsx"}, "column": "lon", "required": True}]}, [("in.xlsx", path)]
    )
    assert messages(report) == ['column "lon" is ambiguous: columns A and C have this header; refer to it by position']


def test_delimiters(tmp_path):
    files = [
        _csv(tmp_path, "semi.csv", 'id;note\na;"x;y"\nb;\n'),
        _csv(tmp_path, "tab.csv", "id\tnote\na\t\n"),
    ]
    report = validate_files(
        {
            "sources": {"semi": {"file": "semi.csv", "delimiter": ";"}, "tab": {"file": "tab.csv", "delimiter": "\t"}},
            "rules": [
                {"name": "semi", "in": "semi", "column": "note", "required": True},
                {"name": "tab", "in": "tab", "column": "note", "required": True},
                {"name": "inline", "in": {"file": "semi.csv", "delimiter": ";"}, "column": "note", "length": [3, 3]},
            ],
        },
        files,
    )
    assert [f["location"]["display"] for f in report.findings] == [
        'semi.csv, row 3, column 2 ("note")',
        'tab.csv, row 2, column 2 ("note")',
    ]
    assert report.rules[2]["checked"] == 1


@pytest.mark.parametrize(
    ("text", "hint"),
    [
        ("id;lon\na;1\n", ' (the header looks ";"-separated; set delimiter: ";")'),
        ("id\tlon\na\t1\n", ' (the header looks "\\t"-separated; set delimiter: "\\t")'),
        ("id|lon\na|1\n", ' (the header looks "|"-separated; set delimiter: "|")'),
        ("id lon\na 1\n", ""),
        ("id,x\na,1\n", ""),
    ],
)
def test_a_missing_column_hints_at_the_delimiter(tmp_path, text, hint):
    report = validate_files(
        {"rules": [{"name": "r", "in": {"file": "in.csv"}, "column": "lon", "required": True}]},
        [_csv(tmp_path, "in.csv", text)],
    )
    assert messages(report) == [f'column "lon" not found{hint}']


@pytest.mark.parametrize("delimiter", ["", ";;", '"', "\n", 1])
def test_invalid_delimiters_are_config_findings(delimiter):
    report = run_in_memory(
        {
            "sources": {"t": {"file": "in.csv", "delimiter": delimiter}},
            "rules": [{"name": "r", "in": "t", "count": [1, 1]}],
        }
    )
    assert messages(report)[0].startswith('source "t" has an invalid delimiter ')
    assert report["rules"][0]["skipped"] is True


# plain lookups


def test_lookups_never_see_built_in_properties():
    report = run_in_memory(
        {
            "sources": {"t": {"file": "in.csv"}},
            "rules": [
                {"name": "in", "in": "toString", "column": "x", "required": True},
                {"name": "ref", "in": "t", "column": "x", "exists_in": {"in": "constructor", "column": "x"}},
                {"name": "template", "path": ".x", "required": True, "message": "{constructor} {toString} {__proto__}"},
                {"name": "path", "path": ".constructor", "required": True},
                {"name": "proto", "path": '["__proto__"].a', "range": [0, 1]},
            ],
        },
        tables={"in.csv": [["x"], ["1"]]},
        document={"__proto__": {"a": 5}},
    )
    assert messages(report) == [
        'source "toString" is not defined in sources',
        'source "constructor" is not defined in sources',
        "{constructor} {toString} {__proto__}",
        "value is missing",
        "value 5 is out of range [0, 1]",
    ]


# summary


def test_summary_counts_values_beyond_max_findings():
    report = table(
        [
            {"name": "e", "in": "t", "column": "v", "range": [0, 1]},
            {"name": "w", "in": "t", "column": "v", "range": [0, 5], "severity": "warning"},
            {"name": "m", "in": "t", "column": "v", "range": [0, 8], "mostly": 0.5},
            {"name": "ok", "in": "t", "column": "v", "required": True},
        ],
        [["v"], [1], [3], [6], [9], [9]],
        max_findings=1,
        colour="red",
    )
    assert report["summary"] == {"errors": 4, "warnings": 6, "failed_rules": 3}
    assert [(r["failed"], r["reported"]) for r in report["rules"]] == [(4, 1), (3, 1), (2, 1), (0, 0)]


def test_format_report_summary_line():
    report = validate_document({"rules": [{"name": "r", "path": ".v[*]", "range": [0, 1]}]}, '{"v": [2, 3]}')
    assert format_report(report).splitlines()[-1] == "2 errors, 0 warnings in 1 rule"
    clean = validate_document({"rules": [{"name": "r", "path": ".v[*]", "range": [0, 1]}]}, '{"v": [1]}')
    assert format_report(clean) == "0 errors, 0 warnings"


# configuration


@pytest.mark.parametrize("value", [0, -1, 1.5, "10", True])
def test_max_findings_must_be_a_positive_whole_number(value):
    report = run_in_memory({"max_findings": value, "rules": []})
    assert messages(report)[0].startswith("validation has an invalid max_findings ")
    assert messages(report)[0].endswith("(it must be a positive whole number); using 100")


@pytest.mark.parametrize("check", ["length", "count"])
def test_length_and_count_bounds(check):
    column = {"column": "v"} if check == "length" else {}
    bad = table([{"name": "r", "in": "t", check: "3", **column}], [["v"], ["a"]])
    assert messages(bad) == [f'"{check}" must be [min, max] or {{min, max}}']
    for bounds, words in [([2, 3], "between 2 and 3"), ({"min": 2}, "at least 2"), ({"max": 0}, "at most 0")]:
        report = table([{"name": "r", "in": "t", check: bounds, **column}], [["v"], ["a"]])
        expected = f'length 1 of value "a" must be {words}' if check == "length" else f"found 1 rows, expected {words}"
        assert messages(report) == [expected]


def test_inline_in_objects_take_every_source_key(tmp_path):
    report = validate_files(
        {
            "rules": [
                {
                    "name": "r",
                    "in": {"file": "in.csv", "header_row": 2, "delimiter": ";", "timezone": "Europe/Berlin"},
                    "column": "at",
                    "range": {"max": "2026-07-01T10:00Z"},
                },
                {
                    "name": "j",
                    "in": {"file": "data.json", "timezone": "Europe/Berlin"},
                    "path": ".at",
                    "range": {"max": "2026-07-01T10:00Z"},
                },
            ]
        },
        [
            _csv(tmp_path, "in.csv", "title\nid;at\na;2026-07-01T12:00\nb;2026-07-01T12:01\n"),
            _csv(tmp_path, "data.json", '{"at": "2026-07-01T12:01"}'),
        ],
    )
    assert [f["location"]["display"] for f in report.findings] == [
        'in.csv, row 4, column 2 ("at")',
        "data.json, .at",
    ]


# bounds


@pytest.mark.parametrize(
    ("check", "message"),
    [
        ({"range": {"min": "2026-02-30"}}, '"range" min "2026-02-30" is not a number or an ISO 8601 date'),
        ({"range": ["26-01-01", 5]}, '"range" min "26-01-01" is not a number or an ISO 8601 date'),
        ({"range": [0, "2026-01-01T24:00"]}, '"range" max "2026-01-01T24:00" is not a number or an ISO 8601 date'),
        (
            {"range": {"exclusive_min": "0000-01-01"}},
            '"range" exclusive_min "0000-01-01" is not a number or an ISO 8601 date',
        ),
        (
            {"range": {"exclusive_max": "2026-01-01t10:00"}},
            '"range" exclusive_max "2026-01-01t10:00" is not a number or an ISO 8601 date',
        ),
        (
            {"range": {"max": "2026-01-01T10:00:00,5"}},
            '"range" max "2026-01-01T10:00:00,5" is not a number or an ISO 8601 date',
        ),
        ({"range": {"min": "a", "max": "m"}}, '"range" min "a" is not a number or an ISO 8601 date'),
        ({"range": {"min": " 2026-01-01"}}, '"range" min " 2026-01-01" is not a number or an ISO 8601 date'),
        ({"range": {"min": [1]}}, '"range" min [1] is not a number or an ISO 8601 date'),
        ({"where": {"column": "v", "gt": "m"}, "required": True}, '"where" gt "m" is not a number or an ISO 8601 date'),
        (
            {"where": {"column": "v", "lte": "2023-02-29"}, "required": True},
            '"where" lte "2023-02-29" is not a number or an ISO 8601 date',
        ),
        (
            {"where": {"column": "v", "gte": None}, "required": True},
            '"where" gte null is not a number or an ISO 8601 date',
        ),
    ],
)
def test_order_bounds_must_be_numbers_or_dates(check, message):
    report = table([{"name": "r", "in": "t", "column": "v", **check}], [["v"], ["x"]])
    assert messages(report) == [message]
    assert report["rules"][0]["skipped"] is True


def test_valid_bounds_and_equality_conditions_accept_any_value():
    report = table(
        [
            {
                "name": "a",
                "in": "t",
                "column": "v",
                "range": {"min": "2026-01-01", "exclusive_max": "2026-12-31T23:59:59.5+01:00"},
            },
            {"name": "b", "in": "t", "column": "v", "range": [-1.5, 1e3]},
            {"name": "c", "in": "t", "where": {"column": "v", "equals": "any text"}, "column": "v", "required": True},
            {"name": "d", "in": "t", "where": {"column": "v", "one_of": ["x", True]}, "column": "v", "required": True},
            {"name": "e", "in": "t", "where": {"column": "v", "lt": 3}, "column": "v", "required": True},
        ],
        [["v"], ["x"]],
    )
    assert not any(r.get("skipped") for r in report["rules"])


@pytest.mark.parametrize(
    ("check", "message"),
    [
        ({"length": [1.5, 2.5], "column": "v"}, '"length" min 1.5 is not a whole number of 0 or more'),
        ({"length": {"max": 2.5}, "column": "v"}, '"length" max 2.5 is not a whole number of 0 or more'),
        ({"length": {"min": -1}, "column": "v"}, '"length" min -1 is not a whole number of 0 or more'),
        ({"count": {"max": 2.5}}, '"count" max 2.5 is not a whole number of 0 or more'),
        ({"count": ["1", 5]}, '"count" min "1" is not a whole number of 0 or more'),
        ({"count": {"min": True}}, '"count" min true is not a whole number of 0 or more'),
    ],
)
def test_length_and_count_bounds_are_whole_numbers(check, message):
    report = table([{"name": "r", "in": "t", **check}], [["v"], ["ab"]])
    assert messages(report) == [message]
    assert report["rules"][0]["skipped"] is True


def test_whole_float_length_and_count_bounds_are_accepted():
    report = table(
        [
            {"name": "l", "in": "t", "column": "v", "length": [1.0, 1.0]},
            {"name": "c", "in": "t", "count": {"max": 0.0}},
        ],
        [["v"], ["ab"]],
    )
    assert messages(report) == ['length 2 of value "ab" must be between 1 and 1', "found 1 rows, expected at most 0"]


def test_inline_in_cannot_use_columns():
    report = table(
        [
            {"name": "a", "in": {"file": "in.csv", "columns": {}}, "column": "v", "required": True},
            {
                "name": "b",
                "in": "t",
                "column": "v",
                "exists_in": {"in": {"file": "in.csv", "columns": {}}, "column": "v"},
            },
        ],
        [["v"], ["x"]],
    )
    assert messages(report) == ['inline "in" cannot use "columns"; define a named source instead'] * 2
    assert all(r["skipped"] for r in report["rules"])


def test_exists_in_path_on_a_table_needs_in():
    report = run_in_memory(
        {
            "sources": {"t": {"file": "in.csv"}},
            "rules": [
                {"name": "no-in", "in": "t", "column": "v", "exists_in": {"path": ".ids[*]"}},
                {"name": "with-in", "in": "t", "column": "v", "exists_in": {"in": "ids.json", "path": ".ids[*]"}},
                {"name": "json", "path": ".v[*]", "exists_in": {"path": ".ids[*]"}},
            ],
        },
        tables={"in.csv": [["v"], ["x"]]},
        json={"ids.json": {"ids": ["x"]}},
        document={"v": ["y"], "ids": ["y"]},
    )
    assert messages(report) == ['"exists_in" with "path" needs "in" when the rule checks a table']
    assert [r.get("skipped", False) for r in report["rules"]] == [True, False, False]
