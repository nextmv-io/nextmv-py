"""
Unit tests for the `nextmv cloud workspace` and `nextmv cloud build` aliases.
"""

import importlib
import inspect
import re
import unittest
from unittest.mock import MagicMock, patch

import typer
from nextmv.cli.cloud import app as cloud_app
from typer.testing import CliRunner

# Aliases and the command trees they alias.
ALIASES = {"workspace": "app", "build": "version"}

# Unset the environment variables that options of the aliases read.
CLEAN_ENV = {
    "NEXTMV_APP_ID": None,
    "NEXTMV_VERSION_ID": None,
    "NEXTMV_WORKSPACE_ID": None,
    "NEXTMV_BUILD_ID": None,
}


class TestCloudAliases(unittest.TestCase):
    """Tests for the aliases of the cloud app and version command trees."""

    def setUp(self):
        self.runner = CliRunner()
        self.commands = typer.main.get_command(cloud_app).commands

    def test_aliases_have_the_same_commands(self):
        for alias, original in ALIASES.items():
            alias_commands = self.commands[alias].commands
            original_commands = self.commands[original].commands

            with self.subTest(alias=alias):
                self.assertEqual(list(alias_commands), list(original_commands))
                for name, command in alias_commands.items():
                    self.assertIs(
                        inspect.unwrap(command.callback),
                        inspect.unwrap(original_commands[name].callback),
                    )

    def test_aliases_are_listed(self):
        result = self.runner.invoke(cloud_app, ["--help"])

        # Ignore ANSI styles (CI enables them) and how the table of commands wraps the help.
        output = re.sub(r"[\s│]+", " ", re.sub(r"\x1b\[[0-9;]*m", "", result.output))

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("build Create and manage Nextmv Cloud workspace builds. Alias of nextmv cloud version.", output)
        self.assertIn("workspace Create, manage, and push Nextmv Cloud workspaces. Alias of nextmv cloud app.", output)

    def test_alias_help_has_no_original_terms(self):
        for alias in ALIASES:
            for name, command in self.commands[alias].commands.items():
                texts = [command.help] + [param.help for param in command.params if param.help]
                for text in texts:
                    with self.subTest(alias=alias, command=name, text=text[:40]):
                        self.assertNotIn("nextmv cloud app ", text)
                        self.assertNotIn("nextmv cloud version ", text)
                        self.assertNotIn("--app-", text)
                        self.assertNotIn("--version-", text)
                        self.assertNotIn("application", text.lower())

    def test_workspace_push_help(self):
        command = self.commands["workspace"].commands["push"]
        options = {param.name: param for param in command.params}

        self.assertIn("nextmv cloud workspace push --workspace-id hare-app --workspace-dir ./my-app", command.help)
        self.assertIn("nextmv cloud workspace push --workspace-id hare-app --build-id v1.0.0", command.help)
        self.assertIn("[magenta]app.yaml[/magenta] in the workspace's root", command.help)
        self.assertEqual(options["app_id"].opts, ["--workspace-id", "--app-id", "-a"])
        self.assertEqual(options["app_id"].envvar, ["NEXTMV_APP_ID", "NEXTMV_WORKSPACE_ID"])
        self.assertEqual(options["app_dir"].opts, ["--workspace-dir", "--app-dir", "-d"])
        self.assertEqual(options["version_id"].opts, ["--build-id", "--version-id", "-v"])
        self.assertEqual(options["version_yes"].opts, ["--build-yes", "--version-yes", "-y"])
        self.assertEqual(options["version_no"].opts, ["--build-no", "--version-no", "-n"])
        self.assertEqual(options["version_yes"].rich_help_panel, "Build control")

    def test_build_create_help(self):
        command = self.commands["build"].commands["create"]
        options = {param.name: param for param in command.params}

        self.assertIn("nextmv cloud build create --workspace-id hare-app --build-id v1", command.help)
        self.assertEqual(options["version_id"].opts, ["--build-id", "--version-id", "-v"])
        self.assertEqual(options["version_id"].envvar, ["NEXTMV_VERSION_ID", "NEXTMV_BUILD_ID"])
        self.assertEqual(options["version_id"].metavar, "BUILD_ID")

    def test_original_help_is_unchanged(self):
        command = self.commands["app"].commands["push"]
        options = {param.name: param for param in command.params}

        self.assertIn("nextmv cloud app push --app-id hare-app --app-dir ./my-app", command.help)
        self.assertEqual(options["app_id"].opts, ["--app-id", "-a"])
        self.assertEqual(options["app_id"].envvar, "NEXTMV_APP_ID")
        self.assertEqual(options["version_yes"].rich_help_panel, "Version control")

    # Patch the module object: `nextmv.cli.cloud.app` is shadowed by the Typer app in the package.
    @patch.object(importlib.import_module("nextmv.cli.cloud.app.get"), "Client")
    @patch.object(importlib.import_module("nextmv.cli.cloud.app.get"), "Application")
    def test_workspace_get(self, mock_application, mock_client):
        mock_application.get.return_value.to_dict.return_value = {"id": "hare-app"}
        cases = [
            (["--workspace-id", "hare-app"], CLEAN_ENV),
            (["--app-id", "hare-app"], CLEAN_ENV),
            ([], {**CLEAN_ENV, "NEXTMV_WORKSPACE_ID": "hare-app"}),
        ]

        for args, env in cases:
            with self.subTest(args=args):
                mock_application.get.reset_mock()
                result = self.runner.invoke(cloud_app, ["workspace", "get", *args], env=env)

                self.assertEqual(result.exit_code, 0, result.output)
                mock_application.get.assert_called_once_with(client=mock_client.return_value, id="hare-app")

    @patch("nextmv.cli.cloud.version.get.build_cloud_app")
    def test_build_get(self, mock_build_cloud_app):
        cloud_application = MagicMock()
        cloud_application.version.return_value.to_dict.return_value = {"id": "v1"}
        mock_build_cloud_app.return_value = (cloud_application, False)

        result = self.runner.invoke(
            cloud_app,
            ["build", "get", "--workspace-id", "hare-app", "--build-id", "v1"],
            env=CLEAN_ENV,
        )

        self.assertEqual(result.exit_code, 0, result.output)
        mock_build_cloud_app.assert_called_once_with(app_id="hare-app", profile=None)
        cloud_application.version.assert_called_once_with(version_id="v1")

    def test_original_rejects_alias_options(self):
        result = self.runner.invoke(cloud_app, ["app", "get", "--workspace-id", "hare-app"], env=CLEAN_ENV)

        self.assertEqual(result.exit_code, 2)
