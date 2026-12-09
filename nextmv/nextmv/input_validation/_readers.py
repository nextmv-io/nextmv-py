"""
Streaming readers for CSV and XLSX files.

Rows are handed to a callback one at a time, so a file is never held in
memory as rows. CSV cells stay strings: the checks convert strictly, which
keeps values such as "007" intact. XLSX files are read with `openpyxl` in
read-only mode, which is an optional dependency (`nextmv[validation]`).
"""

import csv
import datetime
import math
import os
import re
import sys
import warnings
from collections.abc import Callable
from typing import Any

from nextmv.input_validation._js import MS_PER_DAY, JsDate, date_utc, days_from_civil, js_round, to_js_number

RowHandler = Callable[[int, list[Any]], None]
ProgressHandler = Callable[[float], None]

_XLSX_INSTALL_HINT = (
    "Reading .xlsx files for input validation requires the optional dependency openpyxl. "
    'Install it with: pip install "nextmv[validation]"'
)

# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

_CSV_PROGRESS_ROWS = 10000


def read_csv(path: str | os.PathLike, on_row: RowHandler, on_progress: ProgressHandler | None = None) -> None:
    """
    Streams the rows of a CSV file (RFC 4180: quoted fields, doubled quotes,
    CR/LF). Rows are numbered from 1. A UTF-8 byte order mark is dropped and
    invalid UTF-8 is replaced.
    """

    # fields may be larger than the csv module's default limit of 128 KiB
    if csv.field_size_limit() < sys.maxsize:
        try:
            csv.field_size_limit(sys.maxsize)
        except OverflowError:
            csv.field_size_limit(2**31 - 1)
    total = os.path.getsize(path)
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as file:
        reader = csv.reader(file, strict=False)
        for row_number, cells in enumerate(reader, start=1):
            on_row(row_number, cells)
            if on_progress and total > 0 and row_number % _CSV_PROGRESS_ROWS == 0:
                on_progress(min(1.0, file.buffer.tell() / total))
    if on_progress:
        on_progress(1.0)


# ---------------------------------------------------------------------------
# Excel dates
# ---------------------------------------------------------------------------

# built-in number formats that are dates or times (ECMA-376 18.8.30)
BUILT_IN_DATE_FORMATS = frozenset(
    [14, 15, 16, 17, 18, 19, 20, 21, 22, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36]
    + [45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58]
)

_QUOTED = re.compile(r'"[^"]*"')
_ESCAPED = re.compile(r"\\.", re.DOTALL)
_BLOCK = re.compile(r"\[(?![hms]+\])[^\]]*\]", re.IGNORECASE)
_GENERAL = re.compile(r"General", re.IGNORECASE)
_EXPONENT = re.compile(r"[eE][+-]")
_DATE_CODE = re.compile(r"[dmyhs]", re.IGNORECASE)


def is_date_format_code(code: str) -> bool:
    """Whether a number format code formats dates or times."""

    # drop quoted text, escaped characters, and [colour]/[$-locale] blocks;
    # keep elapsed-time blocks like [h]
    stripped = _BLOCK.sub("", _ESCAPED.sub("", _QUOTED.sub("", code)))
    # only the first section (positive numbers) decides
    section = stripped.split(";")[0]
    if _GENERAL.search(section):
        return False
    return _DATE_CODE.search(_EXPONENT.sub("", section)) is not None


# Excel's 1900 date system counts 1900-02-29, which never existed, so serials
# from 61 on are one day ahead; serial 0 is 1899-12-31 for those below
_EPOCH_1900 = date_utc(1899, 11, 30)
_EPOCH_1904 = date_utc(1904, 0, 1)


def excel_serial_to_date(serial: float, is_1904: bool = False) -> JsDate:
    """Converts an Excel serial number to a date (UTC)."""

    if is_1904:
        return JsDate(_EPOCH_1904 + js_round(serial * MS_PER_DAY))
    adjusted = serial + 1 if serial < 61 else serial
    return JsDate(_EPOCH_1900 + js_round(adjusted * MS_PER_DAY))


def _python_datetime_to_date(value: Any) -> Any:
    """A datetime from a `t="d"` cell as a date; naive values are read as UTC."""

    if isinstance(value, datetime.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        days = days_from_civil(value.year, value.month, value.day)
        ms = ((value.hour * 60 + value.minute) * 60 + value.second) * 1000 + value.microsecond // 1000
        return JsDate(days * MS_PER_DAY + ms)
    if isinstance(value, datetime.date):
        return JsDate(days_from_civil(value.year, value.month, value.day) * MS_PER_DAY)
    if isinstance(value, datetime.time):
        ms = ((value.hour * 60 + value.minute) * 60 + value.second) * 1000 + value.microsecond // 1000
        return JsDate(date_utc(1899, 11, 30) + ms)
    return value


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------


class XlsxReadError(Exception):
    """The workbook cannot be opened."""


def _import_openpyxl():
    try:
        import openpyxl
    except ImportError as error:
        raise ImportError(_XLSX_INSTALL_HINT) from error
    return openpyxl


class XlsxWorkbook:
    """
    A workbook opened for streaming its sheets one row at a time.

    Parameters
    ----------
    path : str or os.PathLike
        Path of the .xlsx file.
    """

    def __init__(self, path: str | os.PathLike):
        openpyxl = _import_openpyxl()
        # a file object: openpyxl would otherwise insist on the file extension
        self._file = open(path, "rb")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                self._workbook = openpyxl.load_workbook(self._file, read_only=True, data_only=True, keep_links=False)
        except Exception as error:  # any failure to unzip or parse the workbook
            self._file.close()
            raise XlsxReadError("the file is not a valid XLSX file") from error
        workbook = self._workbook
        # keep numbers as numbers: dates are detected below, like the
        # reference reader does, instead of with openpyxl's own rules
        workbook._date_formats = set()
        workbook._timedelta_formats = set()
        self.sheet_names: list[str] = list(workbook.sheetnames)
        self._is_1904 = workbook.epoch != datetime.datetime(1899, 12, 30)
        self._date_styles = self._get_date_styles()

    def _get_date_styles(self) -> list[bool]:
        workbook = self._workbook
        custom_formats = list(getattr(workbook, "_number_formats", []) or [])
        date_styles = []
        for style in getattr(workbook, "_cell_styles", []) or []:
            format_id = getattr(style, "numFmtId", 0) or 0
            if format_id >= 164:
                index = format_id - 164
                code = custom_formats[index] if index < len(custom_formats) else ""
                date_styles.append(is_date_format_code(code))
            else:
                date_styles.append(format_id in BUILT_IN_DATE_FORMATS)
        return date_styles

    def has_sheet(self, name: str) -> bool:
        return name in self.sheet_names

    def _cell_value(self, cell: Any) -> Any:
        value = cell.value
        if value is None:
            return None
        data_type = getattr(cell, "data_type", "n")
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            style_id = getattr(cell, "_style_id", 0) or 0
            if data_type == "n" and style_id < len(self._date_styles) and self._date_styles[style_id]:
                return excel_serial_to_date(value, self._is_1904)
            return to_js_number(value)
        if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
            return _python_datetime_to_date(value)
        if isinstance(value, str):
            return value
        return str(value)

    def read_sheet(self, name: str, on_row: RowHandler, on_progress: ProgressHandler | None = None) -> None:
        """Streams one sheet; rows are numbered as in Excel (1-based)."""

        worksheet = self._workbook[name]
        if not hasattr(worksheet, "iter_rows"):
            # a chart sheet has no cells
            return
        estimate = getattr(worksheet, "max_row", None) or 0
        # the stored dimensions may be wrong; read every row there is
        worksheet.reset_dimensions()
        last_progress = 0.0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rows = worksheet.iter_rows(min_row=1, min_col=1)
            for row_number, cells in enumerate(rows, start=1):
                values = [self._cell_value(cell) for cell in cells]
                on_row(row_number, values)
                if on_progress and estimate > 0 and row_number % 1000 == 0:
                    fraction = min(1.0, row_number / estimate)
                    if fraction - last_progress >= 0.01:
                        last_progress = fraction
                        on_progress(fraction)
        if on_progress:
            on_progress(1.0)

    def close(self) -> None:
        try:
            self._workbook.close()
        finally:
            self._file.close()
