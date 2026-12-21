"""
Tests for streaming uploads/downloads of (large) multi-file archives to and
from presigned URLs, and how runs use them.

The client tests use a real local HTTP server, so that the full `requests` /
`urllib3` stack is exercised (Content-Length, streaming, retries).
"""

import hashlib
import os
import shutil
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, Mock, patch

import requests
from nextmv.cloud import Application, Client, _archive
from nextmv.cloud.client import _ProgressReader
from nextmv.content_format import ContentFormat
from nextmv.run import RunInformation

_PAYLOAD_SIZE = 3 * 1024 * 1024 + 123  # Not a multiple of any chunk size.


class _Handler(BaseHTTPRequestHandler):
    """Records PUT bodies and serves GET bodies. Behavior is set on the server."""

    def log_message(self, *args):  # Keep test output clean.
        pass

    def do_PUT(self):
        server = self.server
        length = self.headers.get("Content-Length")
        body = self.rfile.read(int(length)) if length is not None else b""
        server.requests.append({"headers": dict(self.headers), "body": body})
        status = server.put_statuses.pop(0) if server.put_statuses else 200
        self.send_response(status)
        self.send_header("Retry-After", "0")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        server = self.server
        status = server.get_status
        body = server.get_body if status == 200 else b"denied"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if server.truncate_get_to is not None:
            body = body[: server.truncate_get_to]  # Send less than announced, then close.
            self.close_connection = True
        self.wfile.write(body)


class _LocalServerTestCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.requests = []
        self.server.put_statuses = []
        self.server.get_status = 200
        self.server.get_body = b""
        self.server.truncate_get_to = None
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/presigned"

        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.payload = os.urandom(_PAYLOAD_SIZE)
        self.file_path = os.path.join(self.tmp, "input.tar.gz")
        with open(self.file_path, "wb") as f:
            f.write(self.payload)

        self.client = Client(api_key="test-key", url="https://api.example.invalid")


class TestUploadToPresignedUrl(_LocalServerTestCase):
    def test_tar_file_is_streamed_not_read_into_memory(self):
        """The body handed to requests is a file wrapper, never the bytes."""
        with patch("requests.Session.put") as mock_put:
            mock_put.return_value = Mock(status_code=200, raise_for_status=Mock())
            self.client.upload_to_presigned_url(data=None, url=self.url, tar_file=self.file_path)

        body = mock_put.call_args.kwargs["data"]
        self.assertIsInstance(body, _ProgressReader)
        self.assertEqual(len(body), _PAYLOAD_SIZE)

    def test_tar_file_upload_sends_content_length_and_full_body(self):
        self.client.upload_to_presigned_url(data=None, url=self.url, tar_file=self.file_path)

        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["headers"].get("Content-Length"), str(_PAYLOAD_SIZE))
        self.assertNotIn("Transfer-Encoding", request["headers"])  # S3 rejects chunked PUTs.
        self.assertEqual(hashlib.sha256(request["body"]).digest(), hashlib.sha256(self.payload).digest())

    def test_tar_file_upload_reports_progress(self):
        calls = []
        self.client.upload_to_presigned_url(
            data=None,
            url=self.url,
            tar_file=self.file_path,
            progress_callback=lambda done, total: calls.append((done, total)),
        )

        self.assertGreater(len(calls), 1)
        self.assertEqual(calls[-1], (_PAYLOAD_SIZE, _PAYLOAD_SIZE))
        self.assertTrue(all(total == _PAYLOAD_SIZE for _, total in calls))

    def test_retry_resends_the_full_file(self):
        """On a retried status, urllib3 rewinds the file and sends it again in full."""
        self.server.put_statuses = [429]

        # Retries are only mounted for https://, mount them for the local http server too.
        real_mount = requests.Session.mount

        def mount(session, prefix, adapter):
            real_mount(session, prefix, adapter)
            real_mount(session, "http://", adapter)

        with patch.object(requests.Session, "mount", mount):
            self.client.upload_to_presigned_url(data=None, url=self.url, tar_file=self.file_path)

        self.assertEqual(len(self.server.requests), 2)
        for request in self.server.requests:
            self.assertEqual(request["headers"].get("Content-Length"), str(_PAYLOAD_SIZE))
            self.assertEqual(request["body"], self.payload)

    def test_string_data_still_uploaded(self):
        self.client.upload_to_presigned_url(data='{"a": 1}', url=self.url)
        self.assertEqual(self.server.requests[0]["body"], b'{"a": 1}')

    def test_missing_tar_file_raises(self):
        with self.assertRaises(ValueError):
            self.client.upload_to_presigned_url(data=None, url=self.url, tar_file=os.path.join(self.tmp, "nope"))

    def test_no_data_and_no_tar_file_raises(self):
        with self.assertRaises(ValueError):
            self.client.upload_to_presigned_url(data=None, url=self.url)

    def test_http_error_is_raised(self):
        self.server.put_statuses = [403]
        with self.assertRaises(requests.HTTPError) as ctx:
            self.client.upload_to_presigned_url(data=None, url=self.url, tar_file=self.file_path)
        self.assertEqual(ctx.exception.response.status_code, 403)


class TestDownloadFromPresignedUrl(_LocalServerTestCase):
    def test_download_writes_full_content_to_file(self):
        self.server.get_body = self.payload
        destination = os.path.join(self.tmp, "out.tar.gz")
        calls = []

        self.client.download_from_presigned_url(
            url=self.url,
            destination=destination,
            progress_callback=lambda done, total: calls.append((done, total)),
        )

        with open(destination, "rb") as f:
            self.assertEqual(f.read(), self.payload)
        self.assertEqual(calls[-1], (_PAYLOAD_SIZE, _PAYLOAD_SIZE))

    def test_download_is_streamed_in_chunks(self):
        self.server.get_body = self.payload
        with patch("requests.Session.get", wraps=requests.Session().get) as mock_get:
            self.client.download_from_presigned_url(url=self.url, destination=os.path.join(self.tmp, "out"))
        self.assertTrue(mock_get.call_args.kwargs["stream"])

    def test_download_http_error_is_raised(self):
        self.server.get_status = 403
        with self.assertRaises(requests.HTTPError) as ctx:
            self.client.download_from_presigned_url(url=self.url, destination=os.path.join(self.tmp, "out"))
        self.assertEqual(ctx.exception.response.status_code, 403)

    def test_interrupted_download_is_friendly(self):
        """A body cut short mid-stream is reported with how far the download got."""
        self.server.get_body = self.payload
        self.server.truncate_get_to = 1024 * 1024
        with self.assertRaises(requests.exceptions.ConnectionError) as ctx:
            self.client.download_from_presigned_url(url=self.url, destination=os.path.join(self.tmp, "out"))
        self.assertIn(f"interrupted after 1048576 of {_PAYLOAD_SIZE} bytes", str(ctx.exception))

    def test_download_connection_error_is_friendly(self):
        with patch("requests.Session.get", side_effect=requests.exceptions.ConnectionError("raw")):
            with self.assertRaises(requests.exceptions.ConnectionError) as ctx:
                self.client.download_from_presigned_url(url=self.url, destination=os.path.join(self.tmp, "out"))
        self.assertIn("unreachable", str(ctx.exception))


class TestUploadDataSizeCheck(unittest.TestCase):
    def test_oversized_tar_file_is_rejected_before_upload(self):
        app = Application(id="app", client=_mock_client())
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "input.tar.gz")
            with open(path, "wb") as f:
                f.write(b"x" * 11)
            with patch.object(_archive, "MULTI_FILE_MAX_COMPRESSED_SIZE", 10):
                with self.assertRaises(ValueError):
                    app.upload_data(upload_url="https://example.invalid", tar_file=path)
        app.client.upload_to_presigned_url.assert_not_called()


def _mock_client() -> Client:
    """A real client (as `Application` validates it) with mocked network methods."""
    client = Client(api_key="test-key", url="https://api.example.invalid")
    client.request = Mock()
    client.upload_to_presigned_url = Mock()
    client.download_from_presigned_url = Mock()
    return client


def _multi_file_run_information() -> MagicMock:
    info = MagicMock()
    info.metadata.format.format_input.input_type = ContentFormat.MULTI_FILE
    info.metadata.format.format_output.output_type = ContentFormat.MULTI_FILE
    info.metadata.input_size = 1
    info.metadata.output_size = 1
    info.metadata.run_is_finalized.return_value = True
    return info


class TestRunMultiFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = Application(id="app", client=_mock_client())
        self.app.client.request.return_value.json.return_value = {"url": "https://s3.example.invalid/x"}

        # A run archive, as Nextmv Cloud would serve it.
        src = os.path.join(self.tmp, "src")
        os.makedirs(os.path.join(src, "sub"))
        with open(os.path.join(src, "sub", "solution.csv"), "w") as f:
            f.write("a,b\n")
        self.archive = os.path.join(self.tmp, "served.tar.gz")
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(os.path.join(src, "sub", "solution.csv"), arcname="sub/solution.csv")

        def fake_download(url, destination, headers=None, progress_callback=None):
            shutil.copy(self.archive, destination)

        self.app.client.download_from_presigned_url.side_effect = fake_download

    def _assert_extracted(self, out):
        with open(os.path.join(out, "sub", "solution.csv")) as f:
            self.assertEqual(f.read(), "a,b\n")
        # The archive is streamed through the download helper, not buffered via `request`.
        self.app.client.download_from_presigned_url.assert_called_once()
        self.assertEqual(self.app.client.request.call_count, 1)

    def test_run_output_streams_and_extracts(self):
        out = os.path.join(self.tmp, "out")
        with patch.object(Application, "run_information", return_value=_multi_file_run_information()):
            self.assertIsNone(self.app.run_output("run-1", output_dir_path=out))
        self._assert_extracted(out)

    def test_run_input_streams_and_extracts(self):
        out = os.path.join(self.tmp, "in")
        with patch.object(Application, "run_information", return_value=_multi_file_run_information()):
            self.assertIsNone(self.app.run_input("run-1", output_dir_path=out))
        self._assert_extracted(out)

    def test_run_output_skips_unsafe_members(self):
        with tarfile.open(self.archive, "w:gz") as tar:
            info = tarfile.TarInfo("../escaped.txt")
            info.size = 0
            tar.addfile(info)
            info = tarfile.TarInfo("kept.txt")
            info.size = 0
            tar.addfile(info)

        out = os.path.join(self.tmp, "out")
        with patch.object(Application, "run_information", return_value=_multi_file_run_information()):
            self.app.run_output("run-1", output_dir_path=out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "escaped.txt")))
        self.assertTrue(os.path.isfile(os.path.join(out, "kept.txt")))


def _run_information(status: str, output_type: str = "multi-file", output_size: int = 4 * 1024**3) -> RunInformation:
    """A real `RunInformation`, shaped like a `GET /runs/{id}/metadata` response."""
    return RunInformation.from_dict(
        {
            "id": "run-1",
            "user_email": "user@example.com",
            "name": "large output",
            "description": "",
            "metadata": {
                "status": status,
                "status_v2": status,
                "created_at": "2026-12-21T17:38:33Z",
                "duration": 9390,
                "input_size": 1024,
                "output_size": output_size,
                "error": "" if status == "succeeded" else "boom",
                "application_id": "app",
                "application_instance_id": "latest",
                "application_version_id": "",
                "run_type": {"type": "standard", "definition_id": "", "reference_id": ""},
                "format": {"input": {"type": "multi-file"}, "output": {"type": output_type}},
            },
        }
    )


class TestRunResultLargeOutput(unittest.TestCase):
    """`run_result` must not depend on `GET /runs/{id}` for succeeded runs with a
    URL download: that endpoint's response time grows with the output size and
    exceeds the API gateway timeout for outputs of about 1 GiB and more."""

    _URL = {"url": "https://s3.example.invalid/output.tar.gz"}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = Application(id="app", client=_mock_client())
        self.out = os.path.join(self.tmp, "out")

        src = os.path.join(self.tmp, "solution.csv")
        with open(src, "w") as f:
            f.write("a,b\n")
        self.archive = os.path.join(self.tmp, "served.tar.gz")
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(src, arcname="solution.csv")
        self.app.client.download_from_presigned_url.side_effect = lambda url, destination, **_: shutil.copy(
            self.archive, destination
        )

    def _respond(self, run_response: dict | None = None):
        """Serves the output URL for `/output` and `run_response` for `/runs/{id}`."""

        def request(method, endpoint, query_params=None, **_):
            response = Mock()
            if endpoint.endswith("/output"):
                response.json.return_value = dict(self._URL)
            elif run_response is not None and endpoint.endswith("/runs/run-1"):
                response.json.return_value = run_response
            else:
                raise AssertionError(f"unexpected request: {method} {endpoint}")
            return response

        self.app.client.request.side_effect = request

    def _endpoints(self) -> list[str]:
        return [c.kwargs["endpoint"] for c in self.app.client.request.call_args_list]

    def test_succeeded_multi_file_skips_run_endpoint(self):
        self._respond()
        with patch.object(Application, "run_information", return_value=_run_information("succeeded")):
            result = self.app.run_result("run-1", output_dir_path=self.out)

        self.assertEqual(self._endpoints(), ["v1/applications/app/runs/run-1/output"])
        with open(os.path.join(self.out, "solution.csv")) as f:
            self.assertEqual(f.read(), "a,b\n")
        self.assertEqual(result.id, "run-1")
        self.assertEqual(result.metadata.output_size, 4 * 1024**3)
        self.assertEqual(result.output, self._URL)  # As before, from the URL response.
        self.assertIn("run-1", result.console_url)

    def test_succeeded_with_polling_skips_run_endpoint(self):
        self._respond()
        with patch.object(Application, "run_information", return_value=_run_information("succeeded")):
            self.app.run_result_with_polling("run-1", output_dir_path=self.out)

        self.assertEqual(self._endpoints(), ["v1/applications/app/runs/run-1/output"])

    def test_succeeded_large_json_skips_run_endpoint(self):
        url_response, json_response = Mock(), Mock()
        url_response.json.return_value = dict(self._URL)
        json_response.json.return_value = {"solution": 42}
        self.app.client.request.side_effect = [url_response, json_response]
        info = _run_information("succeeded", output_type="json", output_size=64 * 1024**2)
        with patch.object(Application, "run_information", return_value=info):
            result = self.app.run_result("run-1")

        self.assertEqual(self._endpoints(), ["v1/applications/app/runs/run-1/output", self._URL["url"]])
        self.assertEqual(result.output, {"solution": 42})

    def test_failed_run_still_uses_run_endpoint_for_error_log(self):
        info = _run_information("failed")
        run_response = info.to_dict() | {"error_log": {"error": "boom", "stdout": "", "stderr": "boom\n"}}
        self._respond(run_response)
        with patch.object(Application, "run_information", return_value=info):
            result = self.app.run_result("run-1", output_dir_path=self.out)

        self.assertEqual(self._endpoints()[0], "v1/applications/app/runs/run-1")
        self.assertEqual(result.error_log.error, "boom")

    def test_run_output_unchanged(self):
        self._respond()
        with patch.object(Application, "run_information", return_value=_run_information("succeeded")):
            self.assertIsNone(self.app.run_output("run-1", output_dir_path=self.out))
        self.assertEqual(self._endpoints(), ["v1/applications/app/runs/run-1/output"])


class TestNewRunInputDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.input_dir = os.path.join(self.tmp, "inputs")
        os.makedirs(self.input_dir)
        with open(os.path.join(self.input_dir, "data.csv"), "w") as f:
            f.write("a,b\n")

        self.app = Application(id="app", client=_mock_client())
        self.app.client.request.return_value.json.return_value = {
            "upload_id": "upload-1",
            "upload_url": "https://s3.example.invalid/x",
            "run_id": "run-1",
        }
        self.uploaded = []

        def fake_upload(data, url, tar_file=None, progress_callback=None, json_configurations=None):
            self.uploaded.append(tar_file)
            self.assertTrue(os.path.isfile(tar_file))

        self.app.client.upload_to_presigned_url.side_effect = fake_upload

    def test_packaged_input_is_uploaded_and_removed(self):
        run_id = self.app.new_run(input_dir_path=self.input_dir)

        self.assertEqual(run_id, "run-1")
        self.assertEqual(len(self.uploaded), 1)
        self.assertFalse(os.path.exists(self.uploaded[0]))
        payload = self.app.client.request.call_args.kwargs["payload"]
        self.assertEqual(payload["upload_id"], "upload-1")
        self.assertEqual(payload["configuration"]["format"]["input"]["type"], "multi-file")

    def test_packaged_input_is_removed_when_upload_fails(self):
        def failing_upload(data, url, tar_file=None, progress_callback=None, json_configurations=None):
            self.uploaded.append(tar_file)
            raise requests.HTTPError("boom")

        self.app.client.upload_to_presigned_url.side_effect = failing_upload
        with self.assertRaises(requests.HTTPError):
            self.app.new_run(input_dir_path=self.input_dir)
        self.assertFalse(os.path.exists(self.uploaded[0]))

    def test_too_many_files_fails_before_upload(self):
        with patch.object(_archive, "MULTI_FILE_MAX_FILE_COUNT", 0):
            with self.assertRaises(ValueError):
                self.app.new_run(input_dir_path=self.input_dir)
        self.app.client.upload_to_presigned_url.assert_not_called()
        self.app.client.request.assert_not_called()  # Not even an upload URL is requested.
