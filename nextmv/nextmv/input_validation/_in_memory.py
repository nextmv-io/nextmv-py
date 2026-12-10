"""Runs the engine over data that is already in memory (used by tests)."""

from typing import Any

from nextmv.input_validation._engine import create_validation_engine
from nextmv.input_validation._js import UNDEFINED, stringify, stringify_text
from nextmv.input_validation._runner import normalize_config


def run_in_memory(
    config: Any,
    tables: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
    document: Any = UNDEFINED,
    default_json_file_name: str | None = None,
) -> dict[str, Any]:
    """
    Validates in-memory data and returns the report as a dict.

    Parameters
    ----------
    config : Any
        The `validation` object.
    tables : dict, optional
        file -> rows (CSV) or file -> sheet -> rows (XLSX); rows are lists of
        cells, starting with sheet row 1.
    json : dict, optional
        file -> parsed JSON document.
    document : Any, optional
        The input's single JSON document.
    default_json_file_name : str, optional
        Display name of the single JSON document.
    """

    engine = create_validation_engine(normalize_config(config), default_json_file_name)
    plan = engine.get_plan()

    for file in plan.json_files:
        if file is None:
            if document is UNDEFINED:
                engine.json_missing(None, "the input has no JSON document")
            else:
                engine.json(None, document)
            continue
        if not json or file not in json:
            engine.json_missing(file, f"file {stringify(file)} not found")
        else:
            engine.json(file, json[file])

    for sheet_plan in plan.sheets:
        file, sheet, delimiter = sheet_plan.file, sheet_plan.sheet, sheet_plan.delimiter
        file_data = (tables or {}).get(file)
        if file_data is None:
            engine.sheet_missing(file, sheet, f"file {stringify(file)} not found", delimiter)
            continue
        if isinstance(file_data, list):
            table = file_data
        else:
            sheet_name = sheet if sheet is not None else next(iter(file_data), None)
            table = None if sheet_name is None else file_data.get(sheet_name)
            if table is None:
                engine.sheet_missing(file, sheet, f"sheet {stringify_text(sheet)} not found", delimiter)
                continue
        engine.begin_sheet(file, sheet, delimiter)
        for index, cells in enumerate(table):
            engine.row(index + 1, list(cells))
        engine.end_sheet()

    return engine.finish()
