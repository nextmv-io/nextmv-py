"""
Validation of run input data against the rules an app declares.

Apps declare rules for their run input in `app.yaml`
(`configuration.content.validation`). This package checks input files
against those rules and reports findings: JSON documents, CSV files and XLSX
workbooks (XLSX needs the optional dependency `openpyxl`, installed with
`nextmv[validation]`). Files are streamed one row at a time. Dates and
datetimes without an offset are read in the `timezone` of their source
(default UTC); patterns use a portable regular expression subset.

The findings, their wording and their order are the same as in the other
implementations of the rule language, which share a set of conformance cases.

Functions
---------
validate_files
    Validates a list of input files.
validate_document
    Validates a single JSON document.
validate_path
    Validates a file or a directory of files.
format_report
    Writes a report as short, human-readable text.
describe_rules
    The rules as readable sentences.
"""

import os
import pathlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nextmv.input_validation._engine import create_validation_engine
from nextmv.input_validation._js import stringify, to_plain
from nextmv.input_validation._runner import InputFile, normalize_config, run_validation
from nextmv.manifest import ManifestInputValidation

__all__ = [
    "ValidationReport",
    "describe_rules",
    "format_report",
    "validate_document",
    "validate_files",
    "validate_path",
]


@dataclass
class ValidationReport:
    """
    The result of validating run input data.

    You can import the `ValidationReport` class from `nextmv.input_validation`:

    ```python
    from nextmv.input_validation import ValidationReport
    ```

    Parameters
    ----------
    enforce : str
        How findings are handled: `none`, `warn` or `block`.
    summary : dict[str, int]
        `errors` and `warnings`: the number of failing values by severity,
        including those beyond `max_findings` (a finding about the rules or
        a source counts once); `failed_rules`: the number of rules with at
        least one failing value.
    rules : list[dict[str, Any]]
        One result per rule, in the order the rules are defined: `rule`,
        `passed`, `checked`, `failed`, `failed_percent`, `reported` and
        `skipped` (when the rule could not run).
    findings : list[dict[str, Any]]
        The findings: `rule`, `severity`, `message`, and `value` and
        `location` where they apply.
    descriptions : list[dict[str, str]]
        A readable sentence per rule (`rule`, `sentence`, `severity`).

    Examples
    --------
    >>> from nextmv.input_validation import validate_document
    >>> rules = {"rules": [{"name": "lon", "path": ".stops[*].lon", "range": [-180, 180]}]}
    >>> report = validate_document(rules, '{"stops": [{"lon": 190.5}]}')
    >>> report.errors, report.findings[0]["message"]
    (1, 'value 190.5 is out of range [-180, 180]')
    """

    enforce: str
    summary: dict[str, int]
    rules: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    descriptions: list[dict[str, str]] = field(default_factory=list)

    @property
    def errors(self) -> int:
        """Number of failing values (and source or rule findings) with severity error."""

        return self.summary["errors"]

    @property
    def warnings(self) -> int:
        """Number of failing values (and source or rule findings) with severity warning."""

        return self.summary["warnings"]

    @property
    def failed_rules(self) -> int:
        """Number of rules with at least one failing value."""

        return self.summary.get("failed_rules", 0)

    @property
    def blocking(self) -> bool:
        """Whether the findings block the run (`enforce` is `block` and there are errors)."""

        return self.enforce == "block" and self.errors > 0

    def to_dict(self) -> dict[str, Any]:
        """
        The report as JSON data: `summary`, `rules` and `findings`.

        Returns
        -------
        dict[str, Any]
            The report, in the same shape and order as the other
            implementations write it.
        """

        return to_plain({"summary": self.summary, "rules": self.rules, "findings": self.findings})

    def to_json(self, indent: int | None = None) -> str:
        """
        The report as JSON text, written exactly like `JSON.stringify` does
        (number formatting, key order and escapes).

        Parameters
        ----------
        indent : int, optional
            Spaces per indentation level; compact when not given.

        Returns
        -------
        str
            The JSON text of `to_dict()`.
        """

        return stringify(self.to_dict(), indent)


def _to_config(rules: Any) -> Any:
    """The `validation` object as plain data."""

    if isinstance(rules, ManifestInputValidation):
        config: dict[str, Any] = {}
        enforce = getattr(rules, "enforce", None)
        if enforce is not None:
            config["enforce"] = getattr(enforce, "value", enforce)
        for key in ("max_findings", "sources", "rules"):
            value = getattr(rules, key, None)
            if value is not None:
                config[key] = value
        config.update(getattr(rules, "model_extra", None) or {})
        return config
    return rules


def _report(result: Any) -> ValidationReport:
    report = result.report
    return ValidationReport(
        enforce=result.enforce,
        summary=report["summary"],
        rules=report["rules"],
        findings=report["findings"],
        descriptions=result.descriptions,
    )


def validate_files(
    rules: dict | ManifestInputValidation,
    files: list[tuple[str, pathlib.Path]],
    on_progress: Callable[[float], None] | None = None,
) -> ValidationReport:
    """
    Validates input files against the rules.

    A rule's `file` is looked up by its full name, then by its base name when
    only one file has that base name. Without an `in: {file: ...}`, a JSON
    rule checks the only JSON file of the input.

    Parameters
    ----------
    rules : dict or ManifestInputValidation
        The `validation` object of the app manifest.
    files : list[tuple[str, pathlib.Path]]
        The input files: the name relative to the input root, with "/"
        separators (e.g. "data/stops.csv"), and the path on disk.
    on_progress : Callable[[float], None], optional
        Called with the fraction (0 to 1) of the work done.

    Returns
    -------
    ValidationReport
        The findings.

    Raises
    ------
    ImportError
        If an XLSX file has to be read and `openpyxl` is not installed.

    Examples
    --------
    >>> report = validate_files(rules, [("input.xlsx", pathlib.Path("data/input.xlsx"))])
    >>> report.blocking
    False
    """

    inputs = [InputFile(full_name=name, path=path) for name, path in files]
    return _report(run_validation(_to_config(rules), inputs, on_progress=on_progress))


def validate_document(rules: dict | ManifestInputValidation, text: str, name: str = "input.json") -> ValidationReport:
    """
    Validates a single JSON document (a run input in the `json` format).

    Parameters
    ----------
    rules : dict or ManifestInputValidation
        The `validation` object of the app manifest.
    text : str
        The JSON document.
    name : str, default="input.json"
        The name of the document, as shown in locations.

    Returns
    -------
    ValidationReport
        The findings.

    Examples
    --------
    >>> report = validate_document({"rules": [{"name": "id", "path": ".id", "required": True}]}, "{}")
    >>> report.findings[0]["location"]["display"]
    'input.json, .id'
    """

    return _report(run_validation(_to_config(rules), [], document_text=text, document_name=name))


def validate_path(rules: dict | ManifestInputValidation, path: str | os.PathLike) -> ValidationReport:
    """
    Validates a file or a directory of input files.

    A directory is validated with all files below it (names relative to the
    directory). A `.json` file is validated as a single JSON document; any
    other file is validated as the only input file.

    Parameters
    ----------
    rules : dict or ManifestInputValidation
        The `validation` object of the app manifest.
    path : str or os.PathLike
        The input file or directory.

    Returns
    -------
    ValidationReport
        The findings.

    Raises
    ------
    FileNotFoundError
        If the path does not exist.
    """

    root = pathlib.Path(path)
    if root.is_dir():
        return validate_files(rules, _list_files(root))
    if not root.exists():
        raise FileNotFoundError(f"input path {str(root)!r} does not exist")
    if root.suffix.lower() == ".json":
        return validate_document(rules, root.read_text(encoding="utf-8-sig", errors="replace"), name=root.name)
    return validate_files(rules, [(root.name, root)])


def _list_files(root: pathlib.Path, prefix: str = "") -> list[tuple[str, pathlib.Path]]:
    files: list[tuple[str, pathlib.Path]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.is_dir():
            files.extend(_list_files(entry, f"{prefix}{entry.name}/"))
        elif entry.is_file():
            files.append((f"{prefix}{entry.name}", entry))
    return files


def describe_rules(rules: dict | ManifestInputValidation) -> list[dict[str, str]]:
    """
    The rules as readable sentences, in rule order.

    Parameters
    ----------
    rules : dict or ManifestInputValidation
        The `validation` object of the app manifest.

    Returns
    -------
    list[dict[str, str]]
        One entry per rule that can run: `rule`, `sentence` and `severity`.

    Examples
    --------
    >>> describe_rules({"rules": [{"name": "lon", "path": ".stops[*].lon", "range": [-180, 180]}]})[0]["sentence"]
    '.stops[*].lon must be between -180 and 180'
    """

    return create_validation_engine(normalize_config(_to_config(rules))).get_rule_descriptions()


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def format_report(report: ValidationReport, max_lines: int | None = None) -> str:
    """
    Writes a report as short, human-readable text.

    Each finding is one line, `✖` for errors and `⚠` for warnings, followed
    by a summary line. Findings beyond `max_lines`, and failures not reported
    because of `max_findings`, are counted.

    Parameters
    ----------
    report : ValidationReport
        The report.
    max_lines : int, optional
        Maximum number of finding lines.

    Returns
    -------
    str
        The text, without a trailing newline.

    Examples
    --------
    >>> print(format_report(report))
    ✖ stop-lon-range  input.json, .stops[1].location.lon: value 190.2 is out of range [-180, 180]
    1 error, 0 warnings in 1 rule
    """

    lines = []
    findings = report.findings
    shown = findings if max_lines is None else findings[: max(0, max_lines)]
    for finding in shown:
        icon = "✖" if finding.get("severity") == "error" else "⚠"
        location = finding.get("location")
        where = f"{location['display']}: " if location and location.get("display") else ""
        lines.append(f"{icon} {finding.get('rule')}  {where}{finding.get('message')}")
    hidden = len(findings) - len(shown)
    if hidden > 0:
        lines.append(f"… {_plural(hidden, 'more finding')} not shown")
    unreported = sum(max(0, result.get("failed", 0) - result.get("reported", 0)) for result in report.rules)
    if unreported > 0:
        capped = [result["rule"] for result in report.rules if result.get("failed", 0) > result.get("reported", 0)]
        lines.append(f"… {_plural(unreported, 'more failure')} not listed (max_findings) in: {', '.join(capped)}")
    summary = f"{_plural(report.errors, 'error')}, {_plural(report.warnings, 'warning')}"
    if report.failed_rules:
        summary += f" in {_plural(report.failed_rules, 'rule')}"
    lines.append(summary)
    return "\n".join(lines)
