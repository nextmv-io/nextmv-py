"""Validation of input files: CSV and XLSX readers, the public API and the text report."""

import datetime
import json
import pathlib
import sys

import openpyxl
import pytest
from nextmv.input_validation import (
    ValidationReport,
    format_report,
    validate_document,
    validate_files,
    validate_path,
)
from nextmv.input_validation._readers import XlsxWorkbook, read_csv

from nextmv import ManifestInputValidation


def write_xlsx(path: pathlib.Path, sheets: dict[str, list[list]], number_formats: dict | None = None) -> pathlib.Path:
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
        for coordinate, number_format in (number_formats or {}).get(name, {}).items():
            sheet[coordinate].number_format = number_format
    workbook.save(path)
    return path


def read_rows(path: pathlib.Path, sheet: str) -> list:
    rows = []
    workbook = XlsxWorkbook(path)
    try:
        workbook.read_sheet(sheet, lambda number, cells: rows.append((number, cells)))
    finally:
        workbook.close()
    return rows


# CSV


def test_csv_handles_quotes_escaped_quotes_crlf_and_a_bom(tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes('\ufeffa,b\r\n"x, y","say ""hi"""\n1,\n"multi\nline",2'.encode())
    rows = []
    read_csv(path, lambda number, cells: rows.append((number, cells)))
    assert rows == [
        (1, ["a", "b"]),
        (2, ["x, y", 'say "hi"']),
        (3, ["1", ""]),
        (4, ["multi\nline", "2"]),
    ]


def test_csv_rows_are_numbered_by_record(tmp_path):
    path = tmp_path / "orders.csv"
    path.write_text('id,note,n\na,"two\nlines",x\n\nb,,2\n', encoding="utf-8")
    report = validate_files(
        {"rules": [{"name": "n", "in": {"file": "orders.csv"}, "column": "n", "type": "integer"}]},
        [("orders.csv", path)],
    )
    assert [f["location"]["display"] for f in report.findings] == ['orders.csv, row 2, column 3 ("n")']


# XLSX


def test_xlsx_reads_sheets_shared_strings_numbers_booleans_gaps_and_dates(tmp_path):
    path = write_xlsx(
        tmp_path / "in.xlsx",
        {
            "first": [["x"]],
            "stops": [
                ["id", "lon", "ok", "day"],
                ["a", 1.5, True, datetime.datetime(2024, 1, 2)],
                [],
                ["b", None, False, 3],
            ],
        },
        {"stops": {"D2": "yyyy-mm-dd"}},
    )
    workbook = XlsxWorkbook(path)
    assert workbook.sheet_names == ["first", "stops"]
    workbook.close()
    rows = read_rows(path, "stops")
    assert rows[0] == (1, ["id", "lon", "ok", "day"])
    assert rows[1][1][:3] == ["a", 1.5, True]
    assert rows[1][1][3].text == "2024-01-02"
    assert rows[-1][0] == 4
    assert rows[-1][1][0] == "b"
    assert rows[-1][1][2] is False
    assert rows[-1][1][3] == 3


def test_xlsx_dates_and_numbers_in_findings(tmp_path):
    path = write_xlsx(
        tmp_path / "input.xlsx",
        {
            "s": [
                ["when", "n"],
                [datetime.datetime(2026, 12, 1, 9, 0), 200.0],
                [datetime.datetime(2026, 12, 1), 90.00200000000001],
            ]
        },
        {"s": {"A2": "yyyy-mm-dd hh:mm", "A3": "dd/mm/yyyy"}},
    )
    report = validate_files(
        {
            "sources": {"s": {"file": "input.xlsx", "sheet": "s"}},
            "rules": [
                {"name": "when", "in": "s", "column": "when", "range": {"max": "2026-11-30"}},
                {"name": "n", "in": "s", "column": "n", "range": [0, 10]},
            ],
        },
        [("input.xlsx", path)],
    )
    assert [(f["value"], f["message"]) for f in report.findings] == [
        ("2026-12-01T09:00", 'value "2026-12-01T09:00" must be at most 2026-11-30'),
        ("2026-12-01", 'value "2026-12-01" must be at most 2026-11-30'),
        (200, "value 200 is out of range [0, 10]"),
        (90.00200000000001, "value 90.00200000000001 is out of range [0, 10]"),
    ]
    assert json.dumps(report.to_dict()["findings"][2]["value"]) == "200"
    assert report.findings[0]["location"]["display"] == 'input.xlsx, sheet "s", row 2, column A ("when")'


def test_xlsx_1904_dates(tmp_path):
    workbook = openpyxl.Workbook()
    workbook.epoch = openpyxl.utils.datetime.CALENDAR_MAC_1904
    sheet = workbook.active
    sheet.title = "s"
    sheet.append(["d"])
    sheet.append([datetime.datetime(2024, 1, 2)])
    sheet["A2"].number_format = "yyyy-mm-dd"
    path = tmp_path / "mac.xlsx"
    workbook.save(path)
    rows = read_rows(path, "s")
    assert rows[1][1][0].text == "2024-01-02"


def test_missing_file_sheet_and_unreadable_workbook(tmp_path):
    path = write_xlsx(tmp_path / "input.xlsx", {"stops": [["id"], ["a"]]})
    broken = tmp_path / "broken.xlsx"
    broken.write_text("not a zip", encoding="utf-8")
    report = validate_files(
        {
            "sources": {
                "stops": {"file": "input.xlsx", "sheet": "stops"},
                "gone": {"file": "input.xlsx", "sheet": "gone"},
                "broken": {"file": "broken.xlsx"},
                "absent": {"file": "absent.csv"},
                "text": {"file": "notes.txt"},
            },
            "rules": [
                {"name": source, "in": source, "column": 1, "required": True}
                for source in ["stops", "gone", "broken", "absent", "text"]
            ],
        },
        [("input.xlsx", path), ("broken.xlsx", broken), ("notes.txt", broken)],
    )
    assert [f["message"] for f in report.findings] == [
        'sheet "gone" not found',
        "broken.xlsx could not be read: the file is not a valid XLSX file",
        'file "absent.csv" not found',
        "notes.txt is not a CSV or XLSX file",
    ]
    assert [r.get("skipped", False) for r in report.rules] == [False, True, True, True, True]


def test_first_sheet_is_used_without_a_sheet_name(tmp_path):
    path = write_xlsx(tmp_path / "input.xlsx", {"one": [["v"], [5]], "two": [["v"], [1]]})
    report = validate_files(
        {"rules": [{"name": "r", "in": {"file": "input.xlsx"}, "column": "v", "range": [0, 1]}]},
        [("input.xlsx", path)],
    )
    assert report.findings[0]["location"]["display"] == 'input.xlsx, row 2, column A ("v")'


def test_xlsx_without_openpyxl_raises_a_clear_error(tmp_path, monkeypatch):
    path = write_xlsx(tmp_path / "input.xlsx", {"s": [["v"], [1]]})
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(ImportError, match=r"nextmv\[validation\]"):
        validate_files(
            {"rules": [{"name": "r", "in": {"file": "input.xlsx"}, "column": "v", "required": True}]},
            [("input.xlsx", path)],
        )


def test_streams_a_large_xlsx(tmp_path):
    path = tmp_path / "big.xlsx"
    workbook = openpyxl.Workbook(write_only=True)
    sheet = workbook.create_sheet("stops")
    sheet.append(["id", "lon"])
    for i in range(50000):
        sheet.append([f"s{i}", 999 if i % 1000 == 0 else 1])
    workbook.save(path)

    progress = []
    report = validate_files(
        {
            "max_findings": 10,
            "sources": {"stops": {"file": "big.xlsx", "sheet": "stops"}},
            "rules": [
                {"name": "lon", "in": "stops", "column": "lon", "range": [-180, 180]},
                {"name": "id", "in": "stops", "column": "id", "unique": True},
            ],
        },
        [("big.xlsx", path)],
        on_progress=progress.append,
    )
    assert [(r["rule"], r["checked"], r["failed"], r["reported"]) for r in report.rules] == [
        ("lon", 50000, 50, 10),
        ("id", 50000, 0, 0),
    ]
    assert len(report.findings) == 10
    assert report.findings[0]["location"]["row"] == 2
    assert progress[-1] == 1
    assert progress == sorted(progress)


# API


def test_validate_document_and_manifest_rules():
    rules = ManifestInputValidation(
        enforce="block",
        max_findings=1,
        rules=[{"name": "lon", "path": ".stops[*].lon", "range": [-180, 180]}],
    )
    report = validate_document(rules, '{"stops": [{"lon": 190.2}, {"lon": -181}]}', name="run.json")
    assert isinstance(report, ValidationReport)
    assert report.enforce == "block"
    # both failing values count, also the one beyond max_findings
    assert report.errors == 2
    assert report.warnings == 0
    assert report.failed_rules == 1
    assert report.blocking
    assert report.to_dict()["rules"][0] == {
        "rule": "lon",
        "passed": False,
        "checked": 2,
        "failed": 2,
        "failed_percent": 100,
        "reported": 1,
    }
    assert report.findings[0]["location"]["display"] == "run.json, .stops[0].lon"
    assert report.descriptions[0]["sentence"] == ".stops[*].lon must be between -180 and 180"


def test_invalid_json_is_an_error_finding():
    report = validate_document({"rules": [{"name": "r", "path": ".x", "required": True}]}, "{nope")
    assert report.findings[0]["rule"] == "input.json"
    assert report.findings[0]["message"].startswith("the input is not valid JSON: ")
    assert report.rules[0]["skipped"] is True


def test_validate_path_on_a_directory_a_json_file_and_a_csv_file(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "stops.csv").write_text("id,n\na,1\nb,x\n", encoding="utf-8")
    (tmp_path / "input.json").write_text('{"stops": []}', encoding="utf-8")
    rules = {
        "rules": [
            {"name": "n", "in": {"file": "data/stops.csv"}, "column": "n", "type": "integer"},
            {"name": "stops", "path": ".stops[*]", "count": {"min": 1}},
        ]
    }
    report = validate_path(rules, tmp_path)
    assert [f["message"] for f in report.findings] == [
        'value "x" is not an integer',
        "found 0 elements, expected at least 1",
    ]
    # the single JSON file of a multi-file input is "the input"
    assert report.findings[1]["location"]["file"] == "input"

    document_report = validate_path(rules, tmp_path / "input.json")
    assert document_report.findings[0]["message"] == 'file "data/stops.csv" not found'
    assert document_report.findings[1]["location"]["file"] == "input.json"

    by_name = {"rules": [{"name": "n", "in": {"file": "stops.csv"}, "column": "n", "type": "integer"}]}
    # a rule file is found by its base name when only one file has it
    assert [f["message"] for f in validate_path(by_name, tmp_path).findings] == ['value "x" is not an integer']
    csv_report = validate_path(by_name, tmp_path / "data" / "stops.csv")
    assert [f["message"] for f in csv_report.findings] == ['value "x" is not an integer']

    with pytest.raises(FileNotFoundError):
        validate_path(rules, tmp_path / "missing")


def test_format_report():
    report = validate_document(
        {
            "max_findings": 1,
            "rules": [
                {"name": "lon", "path": ".stops[*].lon", "range": [-180, 180]},
                {"name": "id", "path": ".stops[*].id", "required": True, "severity": "warning"},
            ],
        },
        '{"stops": [{"lon": 190.2}, {"lon": -181}]}',
    )
    assert format_report(report) == "\n".join(
        [
            "✖ lon  input.json, .stops[0].lon: value 190.2 is out of range [-180, 180]",
            "⚠ id  input.json, .stops[0].id: value is missing",
            "… 2 more failures not listed (max_findings) in: lon, id",
            "2 errors, 2 warnings in 2 rules",
        ]
    )
    assert format_report(report, max_lines=1).splitlines()[1] == "… 1 more finding not shown"


def test_to_json_is_written_like_json_stringify():
    report = validate_document(
        {"rules": [{"name": "n", "path": ".v[*]", "range": {"max": 1}}], "colour": 1},
        '{"v": [2.0, 1e21, 1e-7]}',
    )
    assert report.to_json() == (
        '{"summary":{"errors":2,"warnings":1,"failed_rules":1},"rules":[{"rule":"n","passed":false,"checked":3,"failed":2,'
        '"failed_percent":66.67,"reported":2}],"findings":[{"rule":"validation","severity":"warning",'
        '"message":"validation uses unsupported key colour"},{"rule":"n","severity":"error",'
        '"message":"value 2 must be at most 1","value":2,"location":{"file":"input.json","path":".v[0]",'
        '"display":"input.json, .v[0]"}},{"rule":"n","severity":"error","message":"value 1e+21 must be at most 1",'
        '"value":1e+21,"location":{"file":"input.json","path":".v[1]","display":"input.json, .v[1]"}}]}'
    )
    assert report.to_json(indent=2).startswith('{\n  "summary": {\n    "errors": 2,')
    assert format_report(report).splitlines()[0] == "⚠ validation  validation uses unsupported key colour"
