"""
Unit tests for the `nextmv input validate` CLI command and the run input
checks shared by the run commands.
"""

import json
import os
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import requests
import typer
from nextmv.cli.main import app
from nextmv.cli.validation import check_run_input
from nextmv.cloud import Client
from nextmv.cloud.application import Application
from typer.testing import CliRunner

APP_YAML = """\
type: python
runtime: ghcr.io/nextmv-io/runtime/python:3.11
files:
  - main.py
configuration:
  content:
    format: json
    validation:
      enforce: block
      rules:
        - name: lon-range
          path: .stops[*].lon
          range: [-180, 180]
"""

APP_YAML_NO_RULES = """\
type: python
runtime: ghcr.io/nextmv-io/runtime/python:3.11
files:
  - main.py
"""

GOOD = {"stops": [{"lon": 13.4}, {"lon": -70.1}]}
BAD = {"stops": [{"lon": 13.4}, {"lon": 190.2}]}

RULES = {"enforce": "block", "rules": [{"name": "lon-range", "path": ".stops[*].lon", "range": [-180, 180]}]}


class TestInputValidateCommand(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self._write("app.yaml", APP_YAML)
        self.good = self._write("good.json", json.dumps(GOOD))
        self.bad = self._write("bad.json", json.dumps(BAD))

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    def _invoke(self, args, input=None):
        return self.runner.invoke(app, ["input", "validate"] + args, input=input)

    def test_good_input_passes(self):
        result = self._invoke(["--input", self.good, "--app-dir", self.dir])
        self.assertEqual(result.exit_code, 0, result.output)

    def test_bad_input_fails(self):
        result = self._invoke(["--input", self.bad, "--app-dir", self.dir])
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("lon-range", result.output)
        self.assertIn(".stops[1].lon", result.output)

    def test_fails_on_errors_even_with_warn(self):
        self._write("app.yaml", APP_YAML.replace("enforce: block", "enforce: warn"))
        result = self._invoke(["--input", self.bad, "--app-dir", self.dir])
        self.assertEqual(result.exit_code, 1, result.output)

    def test_json_output(self):
        result = self._invoke(["--input", self.bad, "--app-dir", self.dir, "--output", "json"])
        self.assertEqual(result.exit_code, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertEqual(report["findings"][0]["rule"], "lon-range")

    def test_stdin(self):
        result = self._invoke(["--app-dir", self.dir], input=json.dumps(BAD))
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("lon-range", result.output)

    def test_no_rules(self):
        self._write("app.yaml", APP_YAML_NO_RULES)
        result = self._invoke(["--input", self.bad, "--app-dir", self.dir])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("No input validation rules", result.output)

    def test_instance_needs_app_id(self):
        result = self._invoke(["--input", self.good, "--instance-id", "prod"])
        self.assertNotEqual(result.exit_code, 0)

    def test_invalid_output(self):
        result = self._invoke(["--input", self.good, "--app-dir", self.dir, "--output", "yaml"])
        self.assertNotEqual(result.exit_code, 0)

    @patch("nextmv.cli.input.validate.build_cloud_app")
    def test_rules_from_cloud(self, mock_build):
        cloud_app = MagicMock()
        cloud_app.input_validation.return_value = RULES
        mock_build.return_value = (cloud_app, False)
        result = self._invoke(["--input", self.bad, "--app-id", "my-app", "--instance-id", "prod"])
        self.assertEqual(result.exit_code, 1, result.output)
        cloud_app.input_validation.assert_called_once_with(instance_id="prod", version_id=None)


class TestCheckRunInput(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bad = os.path.join(self.tmp.name, "bad.json")
        with open(self.bad, "w") as f:
            json.dump(BAD, f)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_rules_does_nothing(self):
        check_run_input(rules=None, input=self.bad)

    def test_block_stops(self):
        with self.assertRaises(typer.Exit):
            check_run_input(rules=RULES, input=self.bad)

    def test_warn_continues(self):
        check_run_input(rules={**RULES, "enforce": "warn"}, input=self.bad)

    def test_none_skips(self):
        check_run_input(rules={**RULES, "enforce": "none"}, input=self.bad)

    def test_stdin_block_stops(self):
        with self.assertRaises(typer.Exit):
            check_run_input(rules=RULES, stdin=json.dumps(BAD))

    def test_tar_is_skipped(self):
        tar_path = os.path.join(self.tmp.name, "input.tar.gz")
        with tarfile.open(tar_path, "w:gz") as tar:
            tar.add(self.bad, arcname="bad.json")
        check_run_input(rules=RULES, input=tar_path)


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(response=response)


class TestApplicationInputValidation(unittest.TestCase):
    def _app(self, default_instance_id=None):
        client = MagicMock(spec=Client)
        app = Application(client=client, id="my-app", default_instance_id=default_instance_id)
        return app, client

    def test_instance_endpoint(self):
        app, client = self._app()
        client.request.return_value.json.return_value = RULES
        self.assertEqual(app.input_validation(instance_id="prod"), RULES)
        client.request.assert_called_once_with(method="GET", endpoint=f"{app.endpoint}/instances/prod/input-validation")

    def test_version_endpoint(self):
        app, client = self._app()
        client.request.return_value.json.return_value = RULES
        app.input_validation(version_id="v1")
        client.request.assert_called_once_with(method="GET", endpoint=f"{app.endpoint}/versions/v1/input-validation")

    def test_default_instance(self):
        app, client = self._app(default_instance_id="default-inst")
        client.request.return_value.json.return_value = RULES
        app.input_validation()
        client.request.assert_called_once_with(
            method="GET", endpoint=f"{app.endpoint}/instances/default-inst/input-validation"
        )

    def test_falls_back_to_latest(self):
        app, client = self._app()
        client.request.return_value.json.return_value = RULES
        with patch.object(Application, "get", return_value=Application(client=client, id="my-app")):
            app.input_validation()
        client.request.assert_called_with(method="GET", endpoint=f"{app.endpoint}/instances/latest/input-validation")

    def test_not_found_means_no_rules(self):
        app, client = self._app()
        client.request.side_effect = _http_error(404)
        self.assertIsNone(app.input_validation(instance_id="prod"))

    def test_other_errors_raise(self):
        app, client = self._app()
        client.request.side_effect = _http_error(500)
        with self.assertRaises(requests.HTTPError):
            app.input_validation(instance_id="prod")

    def test_instance_and_version_conflict(self):
        app, _ = self._app()
        with self.assertRaises(ValueError):
            app.input_validation(instance_id="prod", version_id="v1")


if __name__ == "__main__":
    unittest.main()
