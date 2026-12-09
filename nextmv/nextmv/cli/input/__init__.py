"""
This module defines the input command tree for the Nextmv CLI.
"""

import typer

from nextmv.cli.input.validate import app as validate_app

# Set up subcommand application.
app = typer.Typer()
app.add_typer(validate_app)


@app.callback()
def callback() -> None:
    """
    Work with run input data.
    """
    pass
