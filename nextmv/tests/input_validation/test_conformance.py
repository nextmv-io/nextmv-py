"""Runs every case in ./conformance (rules.yaml + input/ -> expected.json)."""

import json
import pathlib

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


def test_has_the_required_cases():
    assert {"excel-cross-sheet-exists-in", "json-stops-lon-range"} <= set(CASE_NAMES)


@pytest.mark.parametrize("case_name", CASE_NAMES)
def test_conformance_case(case_name: str):
    case_dir = CASES_DIR / case_name
    rules = yaml.safe_load((case_dir / "rules.yaml").read_text(encoding="utf-8"))
    case_file = case_dir / "case.json"
    options = json.loads(case_file.read_text(encoding="utf-8")) if case_file.exists() else {}
    input_dir = case_dir / "input"

    if options.get("format") == "json":
        document = options["document"]
        text = (input_dir / document).read_text(encoding="utf-8")
        report = validate_document(rules, text, name=document)
    else:
        report = validate_files(rules, _list_files(input_dir))

    # compare as plain JSON
    actual = json.loads(json.dumps(report.to_dict()))
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    assert actual == expected
    # the same text as the expected file, which is written with JSON.stringify(report, null, 2)
    assert report.to_json(indent=2) + "\n" == (case_dir / "expected.json").read_text(encoding="utf-8")
