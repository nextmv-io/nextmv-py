"""Runs the engine over the files of a run input."""

import datetime
import json
import math
import os
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nextmv.input_validation._engine import ValidationEngine, create_validation_engine
from nextmv.input_validation._js import MAX_SAFE_INTEGER, stringify, to_string
from nextmv.input_validation._readers import XlsxReadError, XlsxWorkbook, read_csv

_LEADING_SLASH = re.compile(r"^\.?/")


@dataclass
class InputFile:
    """An input file: its name relative to the input root, and its path on disk."""

    # the full name, e.g. "data/stops.csv"
    full_name: str
    path: str | os.PathLike

    @property
    def name(self) -> str:
        return self.full_name.rsplit("/", 1)[-1]

    @property
    def format(self) -> str:
        return posixpath.splitext(self.name)[1][1:].lower()


def find_input_file(files: list[InputFile], rule_file: str) -> InputFile | None:
    """Finds a rule's `file` among the input files: by full path, then by name."""

    wanted = _LEADING_SLASH.sub("", rule_file, count=1)
    for file in files:
        if file.full_name == wanted:
            return file
    by_name = [file for file in files if file.name == wanted]
    return by_name[0] if len(by_name) == 1 else None


def _not_found(file: str) -> str:
    return f"file {stringify(file)} not found"


def _parse_int(text: str) -> int | float:
    value = int(text)
    return float(text) if abs(value) >= MAX_SAFE_INTEGER else value


def _reject_constant(name: str) -> Any:
    raise ValueError(f"Unexpected token {name}")


def parse_json(text: str) -> Any:
    """`JSON.parse`: no NaN or Infinity, and integers are float64 like in JavaScript."""

    return json.loads(text, parse_int=_parse_int, parse_constant=_reject_constant)


def _read_text(path: str | os.PathLike) -> str:
    with open(path, encoding="utf-8-sig", errors="replace") as file:
        return file.read()


def normalize_config(value: Any) -> Any:
    """
    The rules as the reference implementation sees them after reading YAML:
    object keys are strings, dates are ISO strings, and integers are float64.
    """

    if isinstance(value, dict):
        return {_normalize_key(key): normalize_config(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_config(item) for item in value]
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= MAX_SAFE_INTEGER:
        try:
            return float(value)
        except OverflowError:
            return math.inf if value > 0 else -math.inf
    return value


def _normalize_key(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, (datetime.date, datetime.datetime)):
        return key.isoformat()
    if key is None:
        return ""
    return to_string(key)


def _run_json(
    engine: ValidationEngine,
    files: list[InputFile],
    document_text: str | None,
    next_step: Callable[[], None],
) -> None:
    for rule_file in engine.get_plan().json_files:
        try:
            if rule_file is None:
                if document_text is not None:
                    engine.json(None, parse_json(document_text))
                else:
                    json_files = [file for file in files if file.format == "json"]
                    if len(json_files) == 1:
                        engine.json(None, parse_json(_read_text(json_files[0].path)))
                    else:
                        engine.json_missing(
                            None,
                            'the input has more than one JSON file; add "in: {file: ...}" to the rule'
                            if json_files
                            else "the input has no JSON document",
                        )
            else:
                file = find_input_file(files, rule_file)
                if file is None:
                    engine.json_missing(rule_file, _not_found(rule_file))
                else:
                    engine.json(rule_file, parse_json(_read_text(file.path)))
        except (ValueError, OSError, RecursionError) as error:
            engine.json_missing(
                rule_file, f"{'the input' if rule_file is None else rule_file} is not valid JSON: {error}"
            )
        next_step()


def _run_sheets(  # noqa: C901
    engine: ValidationEngine,
    files: list[InputFile],
    report: Callable[[float], None],
    next_step: Callable[[], None],
) -> None:
    workbooks: dict[str, XlsxWorkbook] = {}
    try:
        for plan in engine.get_plan().sheets:
            rule_file, sheet = plan.file, plan.sheet
            file = find_input_file(files, rule_file)
            if file is None:
                engine.sheet_missing(rule_file, sheet, _not_found(rule_file))
                next_step()
                continue

            if file.format == "xlsx":
                workbook = workbooks.get(file.full_name)
                if workbook is None:
                    try:
                        workbook = XlsxWorkbook(file.path)
                    except XlsxReadError as error:
                        engine.sheet_missing(rule_file, sheet, f"{rule_file} could not be read: {error}")
                        next_step()
                        continue
                    workbooks[file.full_name] = workbook
                sheet_name = sheet if sheet is not None else (workbook.sheet_names[0] if workbook.sheet_names else None)
                if not sheet_name or not workbook.has_sheet(sheet_name):
                    engine.sheet_missing(rule_file, sheet, f"sheet {stringify(sheet or '')} not found")
                    next_step()
                    continue
                engine.begin_sheet(rule_file, sheet)
                workbook.read_sheet(sheet_name, engine.row, report)
                engine.end_sheet()
                next_step()
                continue

            if file.format == "csv":
                if sheet is not None:
                    engine.sheet_missing(
                        rule_file, sheet, f"{rule_file} is a CSV file and has no sheet {stringify(sheet)}"
                    )
                    next_step()
                    continue
                engine.begin_sheet(rule_file, sheet)
                read_csv(file.path, engine.row, report)
                engine.end_sheet()
                next_step()
                continue

            engine.sheet_missing(rule_file, sheet, f"{rule_file} is not a CSV or XLSX file")
            next_step()
    finally:
        for workbook in workbooks.values():
            try:
                workbook.close()
            except Exception:  # closing is best effort
                pass


@dataclass
class RunResult:
    report: dict[str, Any]
    enforce: str
    descriptions: list[dict[str, str]]


def run_validation(
    config: Any,
    files: list[InputFile],
    document_text: str | None = None,
    document_name: str | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> RunResult:
    """Runs the rules over the input files and returns the report."""

    engine = create_validation_engine(normalize_config(config), default_json_file_name=document_name)
    plan = engine.get_plan()
    total_steps = max(1, len(plan.json_files) + len(plan.sheets))
    completed = 0

    def report(step_fraction: float) -> None:
        if on_progress:
            on_progress(min(1.0, (completed + min(1.0, step_fraction)) / total_steps))

    def next_step() -> None:
        nonlocal completed
        completed += 1
        report(0)

    # JSON first: a table rule may look up values in a JSON document
    _run_json(engine, files, document_text, next_step)
    _run_sheets(engine, files, report, next_step)

    return RunResult(
        report=engine.finish(), enforce=engine.compiled.enforce, descriptions=engine.get_rule_descriptions()
    )
