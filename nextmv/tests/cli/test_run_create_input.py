import os
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from nextmv.cli.cloud.run import create
from nextmv.cloud._archive import package_directory


class TestResolveInputKwargDirectory(unittest.TestCase):
    def setUp(self):
        self.input_dir = tempfile.mkdtemp()
        with open(os.path.join(self.input_dir, "data.csv"), "w") as f:
            f.write("a,b\n1,2\n")

        self.tar_files = []

        def package(dir_path):
            tar_file = package_directory(dir_path)
            self.tar_files.append(tar_file)
            return tar_file

        self.cloud_app = Mock()
        self.cloud_app._package_inputs.side_effect = package
        self.cloud_app.upload_url.return_value = Mock(upload_id="upload-123")

    def tearDown(self):
        shutil.rmtree(self.input_dir, ignore_errors=True)

    def resolve(self, upload_dir: bool) -> dict:
        with patch.object(create, "in_progress"):
            return create.resolve_input_kwarg(
                stdin=None,
                input=self.input_dir,
                managed_input_id=None,
                cloud_app=self.cloud_app,
                upload_dir=upload_dir,
            )

    def test_directory_is_uploaded_with_progress(self):
        kwarg = self.resolve(upload_dir=True)

        self.assertEqual(kwarg, {"upload_id": "upload-123"})
        upload_kwargs = self.cloud_app.upload_data.call_args.kwargs
        self.assertEqual(upload_kwargs["tar_file"], self.tar_files[0])
        self.assertIsNone(upload_kwargs["data"])
        self.assertTrue(callable(upload_kwargs["progress_callback"]))
        self.assertFalse(os.path.exists(self.tar_files[0]), "packaged input should be removed after upload")

    def test_packaged_input_is_removed_when_upload_fails(self):
        self.cloud_app.upload_data.side_effect = RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self.resolve(upload_dir=True)

        self.assertFalse(os.path.exists(self.tar_files[0]))

    def test_limits_are_checked_before_requesting_an_upload_url(self):
        self.cloud_app._package_inputs.side_effect = ValueError("too many files")

        with self.assertRaises(ValueError):
            self.resolve(upload_dir=True)

        self.cloud_app.upload_url.assert_not_called()

    def test_directory_is_passed_through_without_upload_dir(self):
        kwarg = self.resolve(upload_dir=False)

        self.assertEqual(kwarg, {"input_dir_path": self.input_dir})
        self.cloud_app._package_inputs.assert_not_called()
        self.cloud_app.upload_data.assert_not_called()
