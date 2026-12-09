"""
This module defines the input validate command for the Nextmv CLI.
"""

import sys
from typing import Annotated, Any

import typer

from nextmv.cli.configuration.config import build_cloud_app
from nextmv.cli.message import error, info, print_json, success
from nextmv.cli.options import DebugOption, ProfileOption
from nextmv.cli.validation import print_report, rules_from_manifest, validate_run_input

# Set up subcommand application.
app = typer.Typer()


@app.command()
def validate(
    input: Annotated[
        str | None,
        typer.Option(
            "--input",
            "-i",
            help="The input path: a JSON file, a single CSV/Excel file or a directory of input files. "
            "Uses [magenta]stdin[/magenta] (as JSON) if not defined.",
            metavar="INPUT_PATH",
        ),
    ] = None,
    app_dir: Annotated[
        str | None,
        typer.Option(
            "--app-dir",
            "-d",
            help="Directory with the [magenta]app.yaml[/magenta] whose rules to use. "
            "Defaults to the current directory unless --app-id is given.",
            metavar="APP_DIR",
        ),
    ] = None,
    app_id: Annotated[
        str | None,
        typer.Option(
            "--app-id",
            "-a",
            help="Use the rules of this Nextmv Cloud application instead of a local [magenta]app.yaml[/magenta].",
            metavar="APP_ID",
        ),
    ] = None,
    instance_id: Annotated[
        str | None,
        typer.Option(
            "--instance-id",
            help="With --app-id: the instance whose rules to use. Defaults to the application's default instance.",
            metavar="INSTANCE_ID",
        ),
    ] = None,
    version_id: Annotated[
        str | None,
        typer.Option(
            "--version-id",
            help="With --app-id: the version whose rules to use.",
            metavar="VERSION_ID",
        ),
    ] = None,
    output: Annotated[
        str,
        typer.Option(
            "--output",
            "-o",
            help="Output format: [magenta]text[/magenta] (findings on stderr) or "
            "[magenta]json[/magenta] (the full report on stdout).",
            metavar="FORMAT",
        ),
    ] = "text",
    _: DebugOption = False,
    profile: ProfileOption = None,
) -> None:
    """
    Check run input against the input validation rules of an app.

    The rules are the [magenta]configuration.content.validation[/magenta]
    section of the app manifest. They are read from a local
    [magenta]app.yaml[/magenta] (--app-dir), or from a Nextmv Cloud
    application (--app-id). The command exits with a non-zero code if the
    input has error findings, regardless of the enforce setting of the rules.

    [bold][underline]Examples[/underline][/bold]

    - Check a directory of input files against the rules in the current directory's [magenta]app.yaml[/magenta].

        $ [dim]nextmv input validate --input inputs/[/dim]

    - Check a JSON input from [magenta]stdin[/magenta] against the rules of a local app.

        $ [dim]cat input.json | nextmv input validate --app-dir ./my-app[/dim]

    - Check an input against the rules of the [magenta]prod[/magenta] instance of a cloud app, as JSON.

        $ [dim]nextmv input validate --input input.json --app-id hare-app --instance-id prod --output json[/dim]
    """

    _check_arguments(output=output, app_dir=app_dir, app_id=app_id, instance_id=instance_id, version_id=version_id)
    rules, source = _load_rules(
        app_dir=app_dir, app_id=app_id, instance_id=instance_id, version_id=version_id, profile=profile
    )
    if rules is None:
        info(f"No input validation rules found in {source}.")
        return

    stdin = None
    if input is None or input == "":
        stdin = sys.stdin.read().strip() if sys.stdin.isatty() is False else None
        if stdin is None:
            error("Input data must be provided via the --input flag or [magenta]stdin[/magenta].")

    report = validate_run_input(rules={**rules, "enforce": "warn"}, input=input, stdin=stdin)
    if report is None:
        return

    if output == "json":
        print_json(report.to_dict())
    elif report.errors > 0 or report.warnings > 0:
        print_report(report)

    if report.errors > 0:
        raise typer.Exit(code=1)

    if output == "text":
        success("Input passed validation.")


def _check_arguments(
    output: str,
    app_dir: str | None,
    app_id: str | None,
    instance_id: str | None,
    version_id: str | None,
) -> None:
    """Stops the command if the given arguments don't fit together."""

    if output not in ("text", "json"):
        error("Invalid --output value. Must be one of: text, json.")
    if app_id is None and (instance_id is not None or version_id is not None):
        error("--instance-id and --version-id need --app-id.")
    if app_id is not None and app_dir is not None:
        error("Use either --app-dir or --app-id, not both.")


def _load_rules(
    app_dir: str | None,
    app_id: str | None,
    instance_id: str | None,
    version_id: str | None,
    profile: str | None,
) -> tuple[dict[str, Any] | None, str]:
    """Returns the rules to validate against, and a description of where they came from."""

    if app_id is None:
        return rules_from_manifest(app_dir or "."), f"[magenta]{app_dir or '.'}[/magenta]"

    cloud_app, _ = build_cloud_app(app_id=app_id, profile=profile)
    try:
        rules = cloud_app.input_validation(instance_id=instance_id, version_id=version_id)
    except ValueError as e:
        error(str(e))

    return rules, f"application [magenta]{app_id}[/magenta]"
