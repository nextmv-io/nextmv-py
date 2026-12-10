"""
Helpers for validating run input against the input validation rules of an
app manifest, shared by the CLI commands.
"""

import os
import sys
import tarfile
from typing import Annotated, Any

import rich.markup
import typer
from rich.console import Console

from nextmv.cli.message import error, info, success, warning
from nextmv.input_validation import ValidationReport, format_report, validate_document, validate_path
from nextmv.manifest import MANIFEST_FILE_NAME, Manifest

# skip_validation: SkipValidationOption = False
SkipValidationOption = Annotated[
    bool,
    typer.Option(
        "--skip-validation",
        help="Skip checking the input against the input validation rules of the app.",
        rich_help_panel="Input control",
    ),
]


def rules_from_manifest(dirpath: str) -> dict[str, Any] | None:
    """
    Load the input validation rules from the app manifest in a directory.

    Parameters
    ----------
    dirpath : str
        Directory that contains the app manifest.

    Returns
    -------
    dict[str, Any] | None
        The rules, or None if the manifest has no rules.
    """

    try:
        manifest = Manifest.from_yaml(dirpath)
    except FileNotFoundError:
        error(
            f"Manifest file [magenta]{MANIFEST_FILE_NAME}[/magenta] not found in path [magenta]{dirpath}[/magenta], "
            "please check the path and try again."
        )
    except Exception as e:
        error(f"Could not load the manifest: {e}")

    content = manifest.configuration.content if manifest.configuration is not None else None
    if content is None or content.validation is None:
        return None

    return content.validation.to_dict()


def validate_run_input(
    rules: dict[str, Any],
    input: str | None = None,
    stdin: str | None = None,
) -> ValidationReport | None:
    """
    Validate run input given as a path or as stdin text.

    Parameters
    ----------
    rules : dict[str, Any]
        The input validation rules.
    input : str | None
        Path to the input: a file or a directory. A `.tar.gz` file is
        skipped.
    stdin : str | None
        The input as text, read from stdin. Validated as a JSON document.

    Returns
    -------
    ValidationReport | None
        The report, or None if the input could not be validated.
    """

    if rules.get("enforce") == "none":
        return None

    if input is not None and input != "":
        if not os.path.exists(input):
            error(f"Input path [magenta]{input}[/magenta] does not exist.")
        if os.path.isfile(input) and tarfile.is_tarfile(input):
            info("Input validation skipped: archived input is not checked. Pass a directory instead.")
            return None
        return validate_path(rules, input)

    if stdin is not None:
        return validate_document(rules, stdin, name="stdin")

    return None


def print_report(report: ValidationReport, max_lines: int | None = None) -> None:
    """
    Print a human-readable version of a report to stderr.

    Parameters
    ----------
    report : ValidationReport
        The report to print.
    max_lines : int | None
        Maximum number of findings to print.
    """

    console = Console(file=sys.stderr, highlight=False, soft_wrap=True)
    console.print(rich.markup.escape(format_report(report, max_lines=max_lines)))


def check_run_input(
    rules: dict[str, Any] | None,
    input: str | None = None,
    stdin: str | None = None,
) -> None:
    """
    Validate run input before a run is created, print the findings and stop
    the command if the rules block the run.

    With `enforce: block`, error findings stop the command with a non-zero
    exit code. With `enforce: warn`, findings are printed and the run goes
    ahead.

    Parameters
    ----------
    rules : dict[str, Any] | None
        The input validation rules. Nothing is checked if None.
    input : str | None
        Path to the input: a file or a directory.
    stdin : str | None
        The input as text, read from stdin.
    """

    if rules is None:
        return

    report = validate_run_input(rules=rules, input=input, stdin=stdin)
    if report is None:
        return

    if report.errors == 0 and report.warnings == 0:
        success("Input passed validation.")
        return

    print_report(report, max_lines=20)
    if report.blocking:
        error(
            f"Input validation failed with {report.errors} error(s) in {report.failed_rules} rule(s), "
            "so the run was not created. "
            "Fix the input, or pass --skip-validation to create the run anyway."
        )

    warning(f"Input validation found {report.errors} error(s) and {report.warnings} warning(s).")
