"""Locations of findings: files, sheets, rows, cells and JSON paths."""

import re
from typing import Any

from nextmv.input_validation._js import stringify

_SPREADSHEET = re.compile(r".*\.xlsx\Z", re.IGNORECASE | re.DOTALL)


def get_column_letter(position: int) -> str:
    """1 -> A, 27 -> AA."""

    letters = ""
    n = position
    while n > 0:
        remainder = (n - 1) % 26
        letters = chr(65 + remainder) + letters
        n = (n - 1) // 26
    return letters


def is_spreadsheet(file: str) -> bool:
    return _SPREADSHEET.match(file) is not None


def get_source_location(file: str, sheet: str | None) -> dict[str, Any]:
    display = f"{file}, sheet {stringify(sheet)}" if sheet else file
    location: dict[str, Any] = {"file": file}
    if sheet:
        location["sheet"] = sheet
    location["display"] = display
    return location


def get_row_location(file: str, sheet: str | None, row: int) -> dict[str, Any]:
    location = get_source_location(file, sheet)
    location["row"] = row
    location["display"] = f"{location['display']}, row {row}"
    return location


def get_cell_location(file: str, sheet: str | None, row: int, column: int, header: str | None) -> dict[str, Any]:
    location = get_row_location(file, sheet, row)
    column_text = f"column {get_column_letter(column)}" if is_spreadsheet(file) else f"column {column}"
    header_text = f" ({stringify(header)})" if header else ""
    location["column"] = column
    if header:
        location["header"] = header
    location["display"] = f"{location['display']}, {column_text}{header_text}"
    return location


def get_json_location(file: str, path: str) -> dict[str, Any]:
    return {"file": file, "path": path, "display": f"{file}, {path}"}


def format_column_ref(column: int | str) -> str:
    return f"column {column}" if isinstance(column, int) else column
