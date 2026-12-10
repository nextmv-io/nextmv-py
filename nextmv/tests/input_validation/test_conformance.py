"""
Runs every case in ./conformance (rules.yaml + input/ -> expected.json).

Set UPDATE_CONFORMANCE=1 to rewrite the expected files from this
implementation (review the diff afterwards).
"""

import json
import os
import pathlib
import shutil

import pytest
import yaml
from nextmv.input_validation import validate_document, validate_files

CASES_DIR = pathlib.Path(__file__).parent / "conformance"
CASE_NAMES = sorted(entry.name for entry in CASES_DIR.iterdir() if entry.is_dir())


def _list_files(root: pathlib.Path, prefix: str = "") -> list[tuple[str, pathlib.Path]]:
    files = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.is_dir():
            files.extend(_list_files(entry, f"{prefix}{entry.name}/"))
        else:
            files.append((f"{prefix}{entry.name}", entry))
    return files


def write_workbook(description: dict, path: pathlib.Path) -> None:
    """Writes the workbook a case's workbook.json describes (see the README)."""

    import openpyxl
    from openpyxl.utils.datetime import CALENDAR_MAC_1904

    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    if description.get("date1904"):
        workbook.epoch = CALENDAR_MAC_1904
    for sheet_description in description["sheets"]:
        sheet = workbook.create_sheet(sheet_description["name"])
        for row_index, row in enumerate(sheet_description["rows"], start=1):
            for column_index, cell in enumerate(row, start=1):
                if cell is None:
                    continue
                if isinstance(cell, dict):
                    target = sheet.cell(row=row_index, column=column_index, value=cell["number"])
                    target.number_format = cell["format"]
                else:
                    sheet.cell(row=row_index, column=column_index, value=cell)
    workbook.save(path)


def _input_dir(case_dir: pathlib.Path, tmp_path: pathlib.Path) -> pathlib.Path:
    workbook_file = case_dir / "workbook.json"
    if not workbook_file.exists():
        return case_dir / "input"
    input_dir = tmp_path / "input"
    if (case_dir / "input").exists():
        shutil.copytree(case_dir / "input", input_dir)
    else:
        input_dir.mkdir()
    description = json.loads(workbook_file.read_text(encoding="utf-8"))
    write_workbook(description, input_dir / description["file"])
    return input_dir


def test_has_the_required_cases():
    assert {"excel-cross-sheet-exists-in", "json-stops-lon-range", "excel-dates-timezone"} <= set(CASE_NAMES)


@pytest.mark.parametrize("case_name", CASE_NAMES)
def test_conformance_case(case_name: str, tmp_path: pathlib.Path):
    case_dir = CASES_DIR / case_name
    rules = yaml.safe_load((case_dir / "rules.yaml").read_text(encoding="utf-8"))
    case_file = case_dir / "case.json"
    options = json.loads(case_file.read_text(encoding="utf-8")) if case_file.exists() else {}
    input_dir = _input_dir(case_dir, tmp_path)

    if options.get("format") == "json":
        document = options["document"]
        text = (input_dir / document).read_text(encoding="utf-8")
        report = validate_document(rules, text, name=document)
    else:
        report = validate_files(rules, _list_files(input_dir))

    expected_file = case_dir / "expected.json"
    text = report.to_json(indent=2) + "\n"
    if os.environ.get("UPDATE_CONFORMANCE"):
        expected_file.write_text(text, encoding="utf-8")

    # compare as plain JSON
    actual = json.loads(json.dumps(report.to_dict()))
    expected = json.loads(expected_file.read_text(encoding="utf-8"))
    assert actual == expected
    # the same text as the expected file, which is written with JSON.stringify(report, null, 2)
    assert text == expected_file.read_text(encoding="utf-8")
