"""
Unit tests for the aliases of command trees of the Nextmv CLI.
"""

import re
import unittest
from typing import Annotated

import typer
from nextmv.cli.alias import Term, _Rewriter, alias_group
from typer.testing import CliRunner

TERMS = (
    Term(alias="workspace", words=("app", "application")),
    Term(alias="build", words=("version",)),
)


def _sample_cli() -> typer.Typer:
    """
    Build a CLI that registers a sample command tree as "app", and as its
    alias "workspace".
    """

    tree = typer.Typer()

    @tree.command()
    def show(
        app_id: Annotated[
            str,
            typer.Option(
                "--app-id",
                "-a",
                help="The application ID.",
                envvar="SAMPLE_APP_ID",
                metavar="APP_ID",
            ),
        ],
        version_yes: Annotated[
            bool,
            typer.Option(
                "--version-yes",
                help="Create a new version.",
                rich_help_panel="Version control",
            ),
        ] = False,
    ) -> None:
        """
        Show an application.

        $ sample app show --app-id hare-app --version-yes
        """

        print(f"app_id={app_id} version_yes={version_yes}")

    @tree.callback()
    def tree_callback() -> None:
        """
        Manage applications.

        An application has versions.
        """

    cli = typer.Typer()
    cli.add_typer(tree, name="app")
    cli.add_typer(tree, name="workspace", cls=alias_group("sample app", TERMS))

    @cli.callback()
    def cli_callback() -> None:
        """
        A sample CLI.
        """

    return cli


class TestRewriter(unittest.TestCase):
    """Tests for the rewrite rules of help texts and names."""

    def setUp(self):
        self.rewriter = _Rewriter(TERMS)

    def test_text(self):
        cases = [
            ("Create an application.", "Create a workspace."),
            ("An application can make a run.", "A workspace can make a run."),
            ("Create an app.", "Create a workspace."),
            ("List all applications.", "List all workspaces."),
            ("Applications and Apps", "Workspaces and Workspaces"),
            ("The application's root.", "The workspace's root."),
            ("Pushes the app. After the push", "Pushes the workspace. After the push"),
            ("Create a version.", "Create a build."),
            ("Versions are snapshots.", "Builds are snapshots."),
            ("a Nextmv Cloud application version", "a Nextmv Cloud workspace build"),
            ("Version control", "Build control"),
            ("an [magenta]application[/magenta]", "a [magenta]workspace[/magenta]"),
            ("nextmv cloud app push", "nextmv cloud workspace push"),
            ("nextmv cloud version create", "nextmv cloud build create"),
            ("--app-id hare-app --app-dir ./my-app", "--workspace-id hare-app --workspace-dir ./my-app"),
            ("--version-id v1 --version-yes --version-no", "--build-id v1 --build-yes --build-no"),
            ("--default-instance-id burrow", "--default-instance-id burrow"),
            # IDs, paths, file names, and URLs are kept.
            ("hare-app", "hare-app"),
            ("./my-app", "./my-app"),
            ("an [magenta]app.yaml[/magenta] file", "an [magenta]app.yaml[/magenta] file"),
            ("apps.json updated_app.json", "apps.json updated_app.json"),
            ("a version.json file", "a version.json file"),
            ("https://app.example.com/app", "https://app.example.com/app"),
            ("APP_ID", "APP_ID"),
        ]

        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.rewriter.text(text), expected)

    def test_text_article_before_vowel(self):
        rewriter = _Rewriter([Term(alias="object", words=("thing",))])

        self.assertEqual(rewriter.text("A thing and a thing."), "An object and an object.")

    def test_name(self):
        cases = [
            ("--app-id", "--workspace-id"),
            ("--app-dir", "--workspace-dir"),
            ("--version-yes", "--build-yes"),
            ("--application", "--workspace"),
            ("APP_ID", "WORKSPACE_ID"),
            ("VERSION_ID", "BUILD_ID"),
            ("NEXTMV_APP_ID", "NEXTMV_WORKSPACE_ID"),
            ("NEXTMV_VERSION_ID", "NEXTMV_BUILD_ID"),
            ("--default-instance-id", "--default-instance-id"),
            ("CREATE_INSTANCE_ID", "CREATE_INSTANCE_ID"),
            ("--apps", "--apps"),
            ("-a", "-a"),
        ]

        for name, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.rewriter.name(name), expected)


class TestAliasGroup(unittest.TestCase):
    """Tests for a command tree registered with an alias group."""

    def setUp(self):
        self.runner = CliRunner()
        self.cli = _sample_cli()
        self.commands = typer.main.get_command(self.cli).commands

    def test_group_help(self):
        self.assertEqual(
            self.commands["workspace"].help,
            "Manage workspaces. Alias of [code]sample app[/code].\n\nA workspace has builds.",
        )
        self.assertEqual(self.commands["app"].help, "Manage applications.\n\nAn application has versions.")

    def test_command_help(self):
        alias = self.commands["workspace"].commands["show"]
        original = self.commands["app"].commands["show"]

        self.assertEqual(alias.help, "Show a workspace.\n\n$ sample workspace show --workspace-id hare-app --build-yes")
        self.assertEqual(original.help, "Show an application.\n\n$ sample app show --app-id hare-app --version-yes")

    def test_option_aliases(self):
        alias_app_id, alias_version_yes = self.commands["workspace"].commands["show"].params
        original_app_id, original_version_yes = self.commands["app"].commands["show"].params

        self.assertEqual(alias_app_id.opts, ["--workspace-id", "--app-id", "-a"])
        self.assertEqual(alias_app_id.envvar, ["SAMPLE_APP_ID", "SAMPLE_WORKSPACE_ID"])
        self.assertEqual(alias_app_id.metavar, "WORKSPACE_ID")
        self.assertEqual(alias_app_id.help, "The workspace ID.")
        self.assertEqual(alias_version_yes.opts, ["--build-yes", "--version-yes"])
        self.assertEqual(alias_version_yes.help, "Create a new build.")
        self.assertEqual(alias_version_yes.rich_help_panel, "Build control")

        self.assertEqual(original_app_id.opts, ["--app-id", "-a"])
        self.assertEqual(original_app_id.envvar, "SAMPLE_APP_ID")
        self.assertEqual(original_app_id.metavar, "APP_ID")
        self.assertEqual(original_version_yes.opts, ["--version-yes"])
        self.assertEqual(original_version_yes.rich_help_panel, "Version control")

    def test_alias_accepts_alias_and_original_options(self):
        cases = [
            ["--workspace-id", "hare-app", "--build-yes"],
            ["--app-id", "hare-app", "--version-yes"],
            ["-a", "hare-app", "--build-yes"],
        ]

        for args in cases:
            with self.subTest(args=args):
                result = self.runner.invoke(self.cli, ["workspace", "show", *args], env={"SAMPLE_APP_ID": None})
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn("app_id=hare-app version_yes=True", result.output)

    def test_original_rejects_alias_options(self):
        result = self.runner.invoke(
            self.cli,
            ["app", "show", "--workspace-id", "hare-app"],
            env={"SAMPLE_APP_ID": None},
        )

        self.assertEqual(result.exit_code, 2)

    def test_alias_envvar(self):
        result = self.runner.invoke(
            self.cli,
            ["workspace", "show"],
            env={"SAMPLE_APP_ID": None, "SAMPLE_WORKSPACE_ID": "hare-app"},
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("app_id=hare-app", result.output)

    def test_original_envvar_takes_precedence(self):
        result = self.runner.invoke(
            self.cli,
            ["workspace", "show"],
            env={"SAMPLE_APP_ID": "hare-app", "SAMPLE_WORKSPACE_ID": "other-app"},
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("app_id=hare-app", result.output)

    def test_original_ignores_alias_envvar(self):
        result = self.runner.invoke(
            self.cli,
            ["app", "show"],
            env={"SAMPLE_APP_ID": None, "SAMPLE_WORKSPACE_ID": "hare-app"},
        )

        self.assertEqual(result.exit_code, 2)

    def test_missing_option_error_lists_envvars(self):
        cases = [
            (
                "workspace",
                "Missing option '--workspace-id' / '--app-id' / '-a' "
                "(env var: 'SAMPLE_APP_ID', 'SAMPLE_WORKSPACE_ID').",
            ),
            ("app", "Missing option '--app-id' / '-a' (env var: 'SAMPLE_APP_ID')."),
        ]

        for group, expected in cases:
            with self.subTest(group=group):
                result = self.runner.invoke(
                    self.cli,
                    [group, "show"],
                    env={"SAMPLE_APP_ID": None, "SAMPLE_WORKSPACE_ID": None},
                )

                # Ignore ANSI styles, and how the error box wraps the message.
                output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
                output = re.sub(r"[\s│]+", " ", output)

                self.assertEqual(result.exit_code, 2)
                self.assertIn(expected, output)

    def test_group_without_help(self):
        tree = typer.Typer()

        @tree.command()
        def show() -> None:
            pass

        @tree.callback()
        def tree_callback() -> None:
            pass

        cli = typer.Typer()
        cli.add_typer(tree, name="workspace", cls=alias_group("sample app", TERMS))

        @cli.callback()
        def cli_callback() -> None:
            pass

        group = typer.main.get_command(cli).commands["workspace"]

        self.assertEqual(group.help, "Alias of [code]sample app[/code].")
