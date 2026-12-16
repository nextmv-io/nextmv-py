"""
Aliases of command trees for the Nextmv CLI.

An alias registers an existing command tree under another name, which uses
other terms for the same entities. For example, `nextmv cloud workspace` is an
alias of `nextmv cloud app`, where applications are called workspaces. The
commands of an alias run the same code as the original ones. Only their help,
and the names of their options, are rewritten with the terms of the alias.
"""

import inspect
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import typer
from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption

# Help text is only rewritten where a word stands on its own. A word joined to
# a "-", "_", "/", or a file extension is part of an ID, a path, a URL, or a
# file name (e.g. "hare-app", "./my-app", "app.yaml"), which must keep working
# when copied from an example.
_WORD_START = r"(?<![\w./-])"
_WORD_END = r"(?![\w/-]|\.\w)"

# Option names mentioned in help text, e.g. "--app-id".
_OPTION_MENTION = re.compile(r"(?<![\w-])--\w[\w-]*")


@dataclass(frozen=True)
class Term:
    """
    A term of an alias, and the words of the original command tree that it
    replaces.

    Parameters
    ----------
    alias : str
        The term used by the alias, in lowercase and singular, e.g.
        `"workspace"`. Its plural is formed by adding an "s".
    words : tuple[str, ...]
        The words of the original command tree that the term replaces, in
        lowercase and singular, e.g. `("app", "application")`.

    Examples
    --------
    >>> Term(alias="workspace", words=("app", "application"))
    """

    alias: str
    """The term used by the alias."""
    words: tuple[str, ...]
    """The words of the original command tree that the term replaces."""


def alias_group(original: str, terms: Sequence[Term]) -> type[TyperGroup]:
    """
    Create a group class that makes a command tree an alias of another one.

    Pass the class as `cls` when registering the original command tree under
    the name of the alias with `typer.Typer.add_typer`. The commands of the
    alias run the same code as the original ones. When the group is built, the
    help of the group and of every command in it is rewritten with the terms
    of the alias, and the help of the group notes which command tree it is an
    alias of.

    Options whose names, metavars, or environment variables contain a word of
    the terms get an alias for each of them, e.g. `--workspace-id`,
    `WORKSPACE_ID`, and `NEXTMV_WORKSPACE_ID` for `--app-id`, `APP_ID`, and
    `NEXTMV_APP_ID`. The alias option name is listed first, and the original
    one is still accepted. If both environment variables are set, the original
    one takes precedence.

    Typer builds new command objects every time a command tree is registered,
    so the original command tree is not modified.

    Parameters
    ----------
    original : str
        The full name of the original command tree, e.g. `"nextmv cloud app"`,
        which the help of the alias refers to.
    terms : Sequence[Term]
        The terms of the alias.

    Returns
    -------
    type[TyperGroup]
        The group class of the alias.

    Examples
    --------
    >>> terms = [Term(alias="workspace", words=("app", "application"))]
    >>> cloud.add_typer(app_app, name="workspace", cls=alias_group("nextmv cloud app", terms))
    """

    rewriter = _Rewriter(terms)
    note = f"Alias of [code]{original}[/code]."

    class AliasGroup(TyperGroup):
        """A Typer group that rewrites its command tree for an alias."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            rewriter.command(self)
            self.help = _add_note(self.help, note)

    return AliasGroup


def _add_note(help_text: str | None, note: str) -> str:
    """
    Add a note at the end of the first paragraph of a help text, which is the
    part that is shown when listing commands.

    Parameters
    ----------
    help_text : str | None
        The help text.
    note : str
        The note to add.

    Returns
    -------
    str
        The help text with the note.
    """

    if not help_text:
        return note

    first, separator, rest = inspect.cleandoc(help_text).partition("\n\n")

    return f"{first} {note}{separator}{rest}"


class _AliasOption(TyperOption):
    """
    An option of an alias, whose error hint lists all the environment
    variables that it reads.

    `TyperOption` formats its environment variables as a single string, which
    shows a list of them as a Python list, e.g. "(env var: '['A', 'B']')".
    """

    def get_error_hint(self, ctx: typer.Context) -> str:
        """
        Get the hint that identifies the option in error messages, e.g.
        "'--workspace-id' / '--app-id' / '-a' (env var: 'NEXTMV_APP_ID',
        'NEXTMV_WORKSPACE_ID')".

        Parameters
        ----------
        ctx : typer.Context
            The context of the command.

        Returns
        -------
        str
            The error hint.
        """

        # Skip the hint of TyperOption, and use the one of its base class,
        # which only has the option names.
        hint = super(TyperOption, self).get_error_hint(ctx)
        if not self.show_envvar or self.envvar is None:
            return hint

        envvars = [self.envvar] if isinstance(self.envvar, str) else self.envvar
        quoted = ", ".join(f"'{envvar}'" for envvar in envvars)

        return f"{hint} (env var: {quoted})"


class _Rewriter:
    """
    Rewrites commands and their parameters with the terms of an alias.

    Parameters
    ----------
    terms : Sequence[Term]
        The terms of the alias.
    """

    def __init__(self, terms: Sequence[Term]) -> None:
        self._prose: list[tuple[re.Pattern[str], str]] = []
        self._names: list[tuple[re.Pattern[str], str]] = []

        for term in terms:
            # Longer words first, so that a word is not matched by its prefix.
            words = sorted(term.words, key=len, reverse=True)

            # A word, in lowercase or capitalized, in singular or plural, with
            # the article that precedes it, if any, to keep it correct. Rich
            # markup tags may be between the article and the word.
            capitalizable = "|".join(f"[{word[0].upper()}{word[0]}]{re.escape(word[1:])}" for word in words)
            prose = re.compile(
                rf"(?:\b(?P<article>[Aa]n?) (?P<markup>(?:\[[^\]]*\])*))?"
                rf"{_WORD_START}(?P<word>{capitalizable})(?P<plural>s?){_WORD_END}"
            )
            self._prose.append((prose, term.alias))

            # A word as a segment of an option name, a metavar, or an
            # environment variable, e.g. "--app-id", "APP_ID", "NEXTMV_APP_ID".
            segment = "|".join(re.escape(word) for word in words)
            name = re.compile(rf"(?<![^_-])(?:{segment})(?![^_-])", re.IGNORECASE)
            self._names.append((name, term.alias))

    def command(self, command: TyperCommand | TyperGroup) -> None:
        """
        Rewrite a command, its parameters, and its subcommands, in place.

        Parameters
        ----------
        command : TyperCommand | TyperGroup
            The command to rewrite.
        """

        for attribute in ("help", "short_help", "epilog", "rich_help_panel"):
            self._rewrite_text(command, attribute)

        for param in command.params:
            self.param(param)

        if isinstance(command, TyperGroup):
            for subcommand in command.commands.values():
                self.command(subcommand)

    def param(self, param: TyperOption | TyperArgument) -> None:
        """
        Rewrite a parameter in place, adding alias names and environment
        variables to it.

        Parameters
        ----------
        param : TyperOption | TyperArgument
            The parameter to rewrite.
        """

        for attribute in ("help", "rich_help_panel"):
            self._rewrite_text(param, attribute)

        if isinstance(param.metavar, str):
            param.metavar = self.name(param.metavar)

        # The alias names come first, so that they are listed first. Arguments
        # are positional, so their names are not part of the command line.
        if isinstance(param, TyperOption):
            param.opts = self._with_aliases(param.opts, first=True)
            param.secondary_opts = self._with_aliases(param.secondary_opts, first=True)

        # The original environment variables come first, so that they take
        # precedence.
        if isinstance(param.envvar, str):
            envvars = self._with_aliases([param.envvar], first=False)
            param.envvar = envvars[0] if len(envvars) == 1 else envvars
        elif param.envvar:
            param.envvar = self._with_aliases(list(param.envvar), first=False)

        # An option can now read several environment variables, which its
        # error hint must be able to show.
        if type(param) is TyperOption:
            param.__class__ = _AliasOption

    def text(self, text: str) -> str:
        """
        Rewrite a help text with the terms of the alias.

        Parameters
        ----------
        text : str
            The help text.

        Returns
        -------
        str
            The rewritten help text.
        """

        text = _OPTION_MENTION.sub(lambda match: self.name(match.group()), text)
        for pattern, alias in self._prose:
            text = pattern.sub(lambda match, alias=alias: _replace_word(match, alias), text)

        return text

    def name(self, name: str) -> str:
        """
        Rewrite an option name, a metavar, or an environment variable with the
        terms of the alias.

        Parameters
        ----------
        name : str
            The name, e.g. `"--app-id"`, `"APP_ID"`, or `"NEXTMV_APP_ID"`.

        Returns
        -------
        str
            The rewritten name, e.g. `"--workspace-id"`, `"WORKSPACE_ID"`, or
            `"NEXTMV_WORKSPACE_ID"`.
        """

        for pattern, alias in self._names:
            name = pattern.sub(lambda match, alias=alias: alias.upper() if match.group().isupper() else alias, name)

        return name

    def _with_aliases(self, names: list[str], first: bool) -> list[str]:
        """
        Add the aliases of names to them, without duplicates. Short option
        names, such as "-a", have no aliases.

        Parameters
        ----------
        names : list[str]
            The names.
        first : bool
            Whether the aliases come before the names, instead of after them.

        Returns
        -------
        list[str]
            The names and their aliases.
        """

        aliases = [self.name(name) for name in names if not _is_short_option(name)]
        combined = aliases + names if first else names + aliases

        return list(dict.fromkeys(combined))

    def _rewrite_text(self, obj: Any, attribute: str) -> None:
        """
        Rewrite a help text attribute of an object in place, if it is set.

        Parameters
        ----------
        obj : Any
            The object.
        attribute : str
            The name of the attribute.
        """

        value = getattr(obj, attribute, None)
        if isinstance(value, str):
            setattr(obj, attribute, self.text(value))


def _replace_word(match: re.Match[str], alias: str) -> str:
    """
    Replace a word matched in a help text with the term of an alias, keeping
    its capitalization and number, and fixing the article that precedes it.

    Parameters
    ----------
    match : re.Match[str]
        The match of the word.
    alias : str
        The term of the alias.

    Returns
    -------
    str
        The replacement.
    """

    replacement = alias + match["plural"]
    if match["word"][0].isupper():
        replacement = replacement[0].upper() + replacement[1:]

    article = match["article"]
    if article is None:
        return replacement

    new_article = "an" if alias[0] in "aeiou" else "a"
    if article[0].isupper():
        new_article = new_article.capitalize()

    return f"{new_article} {match['markup']}{replacement}"


def _is_short_option(name: str) -> bool:
    """
    Check if a name is a short option name, e.g. "-a".

    Parameters
    ----------
    name : str
        The name.

    Returns
    -------
    bool
        Whether the name is a short option name.
    """

    return name.startswith("-") and not name.startswith("--")
