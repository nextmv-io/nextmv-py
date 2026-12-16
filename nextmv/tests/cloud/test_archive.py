import io
import os
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from nextmv.cloud import _archive
from nextmv.cloud._archive import check_archive_size, package_directory, remove_package, safe_extract


def _write(path: str, content: bytes = b"data") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)


def _tar_with(tar_path: str, members: list[tarfile.TarInfo]) -> None:
    """Creates a .tar.gz archive with the given (crafted) members."""
    with tarfile.open(tar_path, "w:gz") as tar:
        for member in members:
            if member.isfile():
                tar.addfile(member, io.BytesIO(b"x" * member.size))
            else:
                tar.addfile(member)


def _member(name: str, type: bytes = tarfile.REGTYPE, linkname: str = "", size: int = 1) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = type
    info.linkname = linkname
    info.size = size if type == tarfile.REGTYPE else 0
    return info


class TestPackageDirectory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "src")
        _write(os.path.join(self.src, "a.csv"), b"a,b\n1,2\n")
        _write(os.path.join(self.src, "nested", "deep", "b.json"), b'{"x": 1}')
        os.makedirs(os.path.join(self.src, "empty"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_roundtrip_preserves_files_and_relative_paths(self):
        tar_path = package_directory(self.src)
        try:
            self.assertTrue(tar_path.endswith(".tar.gz"))
            dest = os.path.join(self.tmp, "dest")
            safe_extract(tar_path, dest)

            with open(os.path.join(dest, "a.csv"), "rb") as f:
                self.assertEqual(f.read(), b"a,b\n1,2\n")
            with open(os.path.join(dest, "nested", "deep", "b.json"), "rb") as f:
                self.assertEqual(f.read(), b'{"x": 1}')
        finally:
            remove_package(tar_path)

    def test_archive_contains_only_files(self):
        tar_path = package_directory(self.src)
        try:
            with tarfile.open(tar_path) as tar:
                names = sorted(tar.getnames())
            # Archive member names always use "/", whatever the OS.
            self.assertEqual(names, ["a.csv", "nested/deep/b.json"])
        finally:
            remove_package(tar_path)

    def test_uses_compress_level_6(self):
        with patch("tarfile.open", wraps=tarfile.open) as mock_open:
            tar_path = package_directory(self.src)
        remove_package(tar_path)
        self.assertEqual(mock_open.call_args.kwargs["compresslevel"], 6)

    def test_too_many_files_fails_before_compressing(self):
        with (
            patch.object(_archive, "MULTI_FILE_MAX_FILE_COUNT", 1),
            patch("tempfile.mkdtemp") as mock_mkdtemp,
        ):
            with self.assertRaises(ValueError) as ctx:
                package_directory(self.src)
        self.assertIn("2 files", str(ctx.exception))
        self.assertIn("maximum of 1 files", str(ctx.exception))
        mock_mkdtemp.assert_not_called()

    def test_too_large_uncompressed_fails_before_compressing(self):
        with (
            patch.object(_archive, "MULTI_FILE_MAX_UNCOMPRESSED_SIZE", 10),
            patch("tempfile.mkdtemp") as mock_mkdtemp,
        ):
            with self.assertRaises(ValueError) as ctx:
                package_directory(self.src)
        self.assertIn("total size", str(ctx.exception))
        mock_mkdtemp.assert_not_called()

    def test_too_large_compressed_fails_and_cleans_up(self):
        created = []
        real_mkdtemp = tempfile.mkdtemp

        def tracking_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            created.append(path)
            return path

        with (
            patch.object(_archive, "MULTI_FILE_MAX_COMPRESSED_SIZE", 10),
            patch("tempfile.mkdtemp", side_effect=tracking_mkdtemp),
        ):
            with self.assertRaises(ValueError) as ctx:
                package_directory(self.src)
        self.assertIn("exceeds the maximum", str(ctx.exception))
        self.assertEqual(len(created), 1)
        self.assertFalse(os.path.exists(created[0]))

    def test_limits_are_inclusive(self):
        with patch.object(_archive, "MULTI_FILE_MAX_FILE_COUNT", 2):
            remove_package(package_directory(self.src))

    def test_remove_package_removes_temp_dir(self):
        tar_path = package_directory(self.src)
        remove_package(tar_path)
        self.assertFalse(os.path.exists(os.path.dirname(tar_path)))


class TestCheckArchiveSize(unittest.TestCase):
    def test_check_archive_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.tar.gz")
            _write(path, b"x" * 11)
            with patch.object(_archive, "MULTI_FILE_MAX_COMPRESSED_SIZE", 11):
                check_archive_size(path)
            with patch.object(_archive, "MULTI_FILE_MAX_COMPRESSED_SIZE", 10):
                with self.assertRaises(ValueError):
                    check_archive_size(path)

    def test_limits_match_backend(self):
        self.assertEqual(_archive.MULTI_FILE_MAX_FILE_COUNT, 10_000)
        self.assertEqual(_archive.MULTI_FILE_MAX_UNCOMPRESSED_SIZE, 32 * 1024**3)
        self.assertEqual(_archive.MULTI_FILE_MAX_COMPRESSED_SIZE, 5 * 1024**3)


class SafeExtractTests:
    """Shared tests, run with and without `tarfile` extraction filters."""

    has_filter: bool

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.tar_path = os.path.join(self.tmp, "a.tar.gz")
        self.dest = os.path.join(self.tmp, "dest")
        os.makedirs(self.dest)
        patcher = patch.object(_archive, "_HAS_TAR_FILTER", self.has_filter)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _extract_with_unsafe(self, unsafe: tarfile.TarInfo) -> list[str]:
        """Extracts an archive with one unsafe member next to a safe one, asserts only the unsafe one is skipped."""
        _tar_with(self.tar_path, [_member("ok.txt", size=2), unsafe])
        with patch.object(_archive, "log") as mock_log:
            skipped = safe_extract(self.tar_path, self.dest)
        self.assertEqual(len(skipped), 1, skipped)
        self.assertTrue(skipped[0].startswith(unsafe.name))
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "ok.txt")))
        mock_log.assert_called_once()
        self.assertIn("skipped 1 unsafe member", mock_log.call_args.args[0])
        return skipped

    def test_regular_members_are_extracted(self):
        _tar_with(self.tar_path, [_member("dir/file.txt", size=3), _member("top.txt", size=2)])
        with patch.object(_archive, "log") as mock_log:
            self.assertEqual(safe_extract(self.tar_path, self.dest), [])
        mock_log.assert_not_called()
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "dir", "file.txt")))
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "top.txt")))

    def test_relative_symlink_inside_destination_is_allowed(self):
        _tar_with(self.tar_path, [_member("data/a.txt"), _member("link.txt", tarfile.SYMTYPE, "data/a.txt")])
        self.assertEqual(safe_extract(self.tar_path, self.dest), [])
        self.assertTrue(os.path.islink(os.path.join(self.dest, "link.txt")))

    def test_path_traversal_is_skipped(self):
        self._extract_with_unsafe(_member("../evil.txt"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))

    def test_absolute_path_is_skipped_or_contained(self):
        outside = os.path.join(self.tmp, "abs.txt")
        _tar_with(self.tar_path, [_member(outside)])
        safe_extract(self.tar_path, self.dest)
        self.assertFalse(os.path.exists(outside))

    def test_symlink_outside_destination_is_skipped(self):
        self._extract_with_unsafe(_member("link", tarfile.SYMTYPE, "../../etc/passwd"))
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "link")))

    def test_absolute_symlink_is_skipped(self):
        self._extract_with_unsafe(_member("link", tarfile.SYMTYPE, "/etc/passwd"))
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "link")))

    def test_hardlink_outside_destination_is_skipped(self):
        self._extract_with_unsafe(_member("link", tarfile.LNKTYPE, "../outside"))
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "link")))

    def test_device_is_skipped(self):
        self._extract_with_unsafe(_member("dev", tarfile.CHRTYPE))
        self.assertFalse(os.path.lexists(os.path.join(self.dest, "dev")))


@unittest.skipUnless(hasattr(tarfile, "data_filter"), "tarfile extraction filters not available")
class TestSafeExtractWithFilter(SafeExtractTests, unittest.TestCase):
    has_filter = True


class TestSafeExtractFallback(SafeExtractTests, unittest.TestCase):
    has_filter = False
