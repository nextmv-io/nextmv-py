"""
The message module is used to print messages to the user with pre-defined
formatting. Logging, in general, is always printed to stderr.
"""

import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from enum import Enum
from typing import Any

import questionary
import rich
import rich.markup
import typer
from rich.console import Console
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TimeRemainingColumn, TransferSpeedColumn
from rich.rule import Rule

from nextmv.content_format import ContentFormat
from nextmv.input import InputFormat

# Shared questionary style that matches the CLI's [code] tag rendering:
# bold with no color overrides, letting the terminal's default foreground
# color show through.
_QUESTIONARY_STYLE = questionary.Style(
    [
        ("qmark", "noinherit"),
        ("question", "noinherit"),
        ("answer", "fg:ansimagenta"),
        ("pointer", "fg:ansimagenta bold"),
        ("highlighted", "fg:ansimagenta bold underline"),
        ("selected", ""),
        ("instruction", "fg:ansiyellow italic"),
    ]
)


def message(msg: str, emoji: str | None = None, indents: int = 0) -> None:
    """
    Pretty-print a message. Your message should end with a period. The use of
    emojis is encouraged to give context to the message. An emoji should be a
    string as specified in:
    https://rich.readthedocs.io/en/latest/markup.html#emoji.

    Parameters
    ----------
    msg : str
        The message to display.
    emoji : str | None
        An optional emoji to prefix the message. If None, no emoji is used. The
        emoji should be a string as specified in:
        https://rich.readthedocs.io/en/latest/markup.html#emoji. For example:
        `:hourglass_flowing_sand:`.
    indents : int
        The number of indents to prefix the message with. Each indent is 4
        spaces. Default is 0.
    """

    msg = _format(msg)
    if emoji:
        msg = f"{emoji} {msg}"

    if indents > 0:
        msg = "    " * indents + msg

    console = Console(file=sys.stderr, highlight=False)
    console.print(msg)


def info(msg: str) -> None:
    """
    Pretty-print an informational message. Your message should end with a
    period.

    Parameters
    ----------
    msg : str
        The informational message to display.
    """

    message(msg, emoji=":bulb:")


def in_progress(msg: str) -> None:
    """
    Pretty-print an in-progress message with an hourglass emoji. Your message
    should end with a period.

    Parameters
    ----------
    msg : str
        The in-progress message to display.
    """

    message(msg, emoji=":hourglass_flowing_sand:")


@contextmanager
def transfer_progress(msg: str) -> Iterator[Callable[[int, int | None], None]]:
    """
    Show a progress bar for a file transfer on stderr. Yields a callback to
    report progress with the number of bytes transferred so far and the
    total number of bytes, if known. The bar is removed when done. Without a
    terminal (e.g., when stderr is redirected), only the message is printed.

    Parameters
    ----------
    msg : str
        The message to display next to the progress bar.
    """

    console = Console(file=sys.stderr, highlight=False)
    if not console.is_terminal:
        in_progress(msg)
        yield lambda done, total: None
        return

    progress = Progress(
        TextColumn(f":hourglass_flowing_sand: {_format(msg)}"),
        BarColumn(),
        DownloadColumn(binary_units=True),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=True,
    )
    task = progress.add_task("transfer", total=None)

    def callback(done: int, total: int | None) -> None:
        progress.update(task, completed=done, total=total)

    with progress:
        yield callback


def success(msg: str) -> None:
    """
    Pretty-print a success message. Your message should end with a period.

    Parameters
    ----------
    msg : str
        The success message to display.
    """

    message(msg, emoji=":white_check_mark:")


def warning(msg: str) -> None:
    """
    Pretty-print a warning message. Your message should end with a period.

    Parameters
    ----------
    msg : str
        The warning message to display.
    """

    msg = _format(msg)
    console = Console(file=sys.stderr, highlight=False)
    console.print(f":construction: [yellow] Warning:[/yellow] {msg}")


def error(msg: str, should_exit: bool = True) -> None:
    """
    Pretty-print an error message and optionally exit with code 1. Your message should end
    with a period.

    Parameters
    ----------
    msg : str
        The error message to display.
    should_exit : bool, optional
        Whether to exit the program with code 1. Default is True.

    Raises
    ------
    typer.Exit
        Exits the program with code 1 if `should_exit` is True.
    """

    msg = _format(msg)
    console = Console(file=sys.stderr, highlight=False)
    console.print(f":x: [red]Error:[/red] {msg}")

    if should_exit:
        raise typer.Exit(code=1)


def print_json(data: dict[str, Any] | list[dict[str, Any]]) -> None:
    """
    Pretty-print json-serializable data as JSON to stdout.

    Parameters
    ----------
    data : dict[str, Any] | list[dict[str, Any]]
        The data to print as JSON.
    """

    rich.print_json(data=data)


def enum_values(enum_class: Enum) -> str:
    """
    Get a nicely formatted string of the values of an Enum class, using commas
    and an oxford comma.

    Parameters
    ----------
    enum_class : Enum
        The Enum class to get the values from.

    Returns
    -------
    str
        A nicely formatted string of the values of the Enum class.
    """

    values = [f"[magenta]{member.value}[/magenta]" for member in enum_class]
    if len(values) == 0:
        return ""
    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        return " and ".join(values)

    return ", ".join(values[:-1]) + ", and " + values[-1]


def confirmation(msg: str, default: bool = False) -> bool:
    """
    Prompt the user to get a yes/no confirmation.

    Parameters
    ----------
    msg : str
        The message to display to the user.
    default : bool, optional
        The default value if the user just presses Enter. Default is False.

    Returns
    -------
    bool
        True if the user confirmed, False otherwise.
    """

    # If this is not an interactive terminal, do not ask for confirmation, to
    # avoid hanging indefinitely waiting for a user response.
    if not sys.stdin.isatty():
        return default

    # Rich renders markup (e.g. [magenta]...[/magenta]) correctly; questionary
    # cannot, so we print the question via Rich first and then show a plain
    # arrow-key Yes/No picker.
    console = Console(file=sys.stderr, highlight=False)
    console.print(msg)
    result = choice(
        msg="Confirm",
        choices=["Yes", "No"],
        default="Yes" if default else "No",
    )

    return result == "Yes"


def choice(msg: str, choices: Sequence[str | questionary.Choice], default: str | None = None) -> str:
    """
    Prompt the user to select one option from a list of choices.

    Parameters
    ----------
    msg : str
        The message to display as the selection prompt.
    choices : Sequence[str | questionary.Choice]
        The available options the user can choose from. Use questionary.Choice
        for more control.
    default : str | None, optional
        The option that is pre-selected when the prompt appears. Defaults to
        the first option when omitted or ``None``.

    Returns
    -------
    str
        The option selected by the user.

    Raises
    ------
    typer.Exit
        Exits the program with code 1 if the operation is cancelled or no
        selection is made.
    """

    # Resolve default to the first choice when not explicitly provided.
    resolved_default: str = default if default is not None else (str(choices[0]) if choices else "")

    # If this is not an interactive terminal, do not ask for confirmation, to
    # avoid hanging indefinitely waiting for a user response.
    if not sys.stdin.isatty():
        return resolved_default

    try:
        kbi_msg = str(rich.markup.render(":x:")) + " Operation cancelled by user."
        selection = questionary.select(
            msg,
            choices=choices,
            default=resolved_default,
            qmark=str(rich.markup.render(":bulb:")),
            style=_QUESTIONARY_STYLE,
        ).ask(
            kbi_msg=kbi_msg,
        )
    except Exception as e:
        error(f"Operation cancelled by user: {e}")

    if selection is None:
        error("No selection made.")

    return selection


def directory_path(msg: str, default: str, only_directories: bool = True) -> str:
    """
    Prompt the user to enter or select a directory or file path.

    Parameters
    ----------
    msg : str
        The message to display as the path prompt.
    default : str, optional
        The default path pre-filled in the prompt.
    only_directories : bool, optional
        If True, only directories are shown in the file chooser. If False,
        both directories and files are shown. Default is True.

    Returns
    -------
    str
        The path entered or selected by the user.

    Raises
    ------
    typer.Exit
        Exits the program with code 1 if the operation is cancelled or no
        path is provided.
    """

    # If this is not an interactive terminal, do not ask for confirmation, to
    # avoid hanging indefinitely waiting for a user response.
    if not sys.stdin.isatty():
        return default

    # Rich renders markup (e.g. [magenta]...[/magenta]) correctly; questionary
    # cannot, so we print the question via Rich first and then show a plain
    # path prompt.
    console = Console(file=sys.stderr, highlight=False)
    console.print(msg)
    try:
        kbi_msg = str(rich.markup.render(":x:")) + " Operation cancelled by user."
        dirpath = questionary.path(
            message="Path (press Tab to browse)",
            default=default,
            only_directories=only_directories,
            qmark=str(rich.markup.render(":bulb:")),
            style=_QUESTIONARY_STYLE,
            complete_while_typing=True,
        ).ask(
            kbi_msg=kbi_msg,
        )
    except Exception as e:
        error(f"Operation cancelled by user: {e}")

    if dirpath is None:
        error("No directory path provided.")

    return dirpath


def rule() -> None:
    """
    Print a horizontal rule to stderr.
    """

    console = Console(file=sys.stderr, highlight=False)
    console.print(Rule(style="magenta"))


def parse_content_format(content_format: InputFormat | None) -> ContentFormat | InputFormat | None:
    """
    This function is used to print a warning message when a deprecated content
    format is used, and parse to the appropriate `ContentFormat`.

    In CLI uses, we need to keep the original type as `InputFormat` to be able
    to accept deprecated content formats, but we translate the appropriate type
    here.

    Parameters
    ----------
    content_format : InputFormat | None
        The content format to parse.

    Returns
    -------
    ContentFormat | InputFormat | None
        The parsed content format. If the content format is deprecated, a
        warning is printed and the original content format is returned.
    """

    if content_format is None:
        return None

    if content_format == InputFormat.JSON:
        return ContentFormat.JSON

    if content_format == InputFormat.MULTI_FILE:
        return ContentFormat.MULTI_FILE

    warning(
        f"--content-format set to [magenta]{content_format.value}[/magenta], which is deprecated. "
        "Please use a valid --content-format."
    )

    return content_format


def _format(msg: str) -> str:
    """
    Format a message to ensure it ends with a period.

    Parameters
    ----------
    msg : str
        The message to format.
    """
    msg = msg.rstrip("\n")
    if msg and msg[-1].isalnum():
        msg += "."

    return msg
