"""
Helpers for packaging and extracting the `.tar.gz` archives that carry
multi-file run inputs and outputs to and from Nextmv Cloud.

Packaging validates the archive against the maximum limits supported by
Nextmv Cloud before anything is uploaded, so that users get a clear error
early instead of after a long upload. Note that these are the absolute
maximums: the limits that apply to a given account may be lower, and are
enforced by Nextmv Cloud.
"""

import os
import shutil
import tarfile
import tempfile

from nextmv.cache import format_bytes
from nextmv.logger import log

MULTI_FILE_MAX_FILE_COUNT: int = 10_000
"""int: Maximum number of files in a multi-file archive."""

MULTI_FILE_MAX_UNCOMPRESSED_SIZE: int = 32 * 1024**3
"""int: Maximum total size of the files in a multi-file archive (32 GiB)."""

MULTI_FILE_MAX_COMPRESSED_SIZE: int = 5 * 1024**3
"""int: Maximum size of a multi-file `.tar.gz` archive (5 GiB). This is the
maximum size of a single PUT to a presigned S3 URL."""

_COMPRESS_LEVEL: int = 6
"""int: gzip compression level used for packaging. Level 6 (the gzip default)
compresses as well as level 9 (the `tarfile` default) for typical input data,
but is more than twice as fast, which matters for archives of several GiB."""

_PACKAGE_FILE_NAME: str = "inputs.tar.gz"
"""str: Name of the archive created when packaging a directory."""

_HAS_TAR_FILTER: bool = hasattr(tarfile, "data_filter")
"""bool: Whether `tarfile` supports extraction filters (Python 3.10.12+,
3.11.4+ and 3.12+)."""


def package_directory(dir_path: str) -> str:
    """
    Packages all the files in a directory (recursively) into a `.tar.gz`
    archive, created in a new temporary directory.

    The caller owns the archive and should remove it with `remove_package`
    once it is no longer needed.

    Parameters
    ----------
    dir_path : str
        Path to the directory to package.

    Returns
    -------
    str
        Path to the created archive.

    Raises
    ------
    ValueError
        If the files exceed the maximum file count or uncompressed size, or
        the resulting archive exceeds the maximum compressed size.
    """

    # Collect the files first, so that limits are checked before spending
    # time on compression.
    files: list[tuple[str, str]] = []
    total_size = 0
    for root, _, file_names in os.walk(dir_path):
        for file_name in file_names:
            if file_name == _PACKAGE_FILE_NAME:
                continue

            file_path = os.path.join(root, file_name)
            if os.path.isdir(file_path):
                continue

            files.append((file_path, os.path.relpath(file_path, start=dir_path)))
            total_size += os.lstat(file_path).st_size

    if len(files) > MULTI_FILE_MAX_FILE_COUNT:
        raise ValueError(
            f"directory {dir_path} contains {len(files)} files, which exceeds the maximum of "
            f"{MULTI_FILE_MAX_FILE_COUNT} files"
        )

    if total_size > MULTI_FILE_MAX_UNCOMPRESSED_SIZE:
        raise ValueError(
            f"files in directory {dir_path} have a total size of {_size(total_size)}, which exceeds "
            f"the maximum of {_size(MULTI_FILE_MAX_UNCOMPRESSED_SIZE)}"
        )

    tar_path = os.path.join(tempfile.mkdtemp(prefix="nextmv-inputs-out-"), _PACKAGE_FILE_NAME)
    try:
        with tarfile.open(tar_path, "w:gz", compresslevel=_COMPRESS_LEVEL) as tar:
            for file_path, arcname in files:
                tar.add(file_path, arcname=arcname)

        check_archive_size(tar_path)
    except BaseException:
        remove_package(tar_path)
        raise

    return tar_path


def check_archive_size(tar_path: str | os.PathLike) -> None:
    """
    Checks that an archive does not exceed the maximum compressed size.

    Parameters
    ----------
    tar_path : str | os.PathLike
        Path to the archive.

    Raises
    ------
    ValueError
        If the archive exceeds the maximum compressed size.
    """

    size = os.path.getsize(tar_path)
    if size > MULTI_FILE_MAX_COMPRESSED_SIZE:
        raise ValueError(
            f"archive {tar_path} has a size of {_size(size)}, which exceeds the maximum of "
            f"{_size(MULTI_FILE_MAX_COMPRESSED_SIZE)}"
        )


def remove_package(tar_path: str) -> None:
    """
    Removes an archive created by `package_directory`, including the
    temporary directory that holds it.

    Parameters
    ----------
    tar_path : str
        Path to the archive, as returned by `package_directory`.
    """

    shutil.rmtree(os.path.dirname(tar_path), ignore_errors=True)


def safe_extract(tar_path: str | os.PathLike, destination: str | os.PathLike) -> list[str]:
    """
    Extracts a (compressed) tar archive, skipping members that would end up
    outside of the destination, links pointing outside of it, and special
    files such as devices. Skipped members are reported as a warning, all
    other members are extracted.

    Uses the `data` extraction filter where `tarfile` supports it, and an
    equivalent check of the members otherwise.

    Parameters
    ----------
    tar_path : str | os.PathLike
        Path to the archive.
    destination : str | os.PathLike
        Directory to extract the archive to.

    Returns
    -------
    list[str]
        The skipped members, each with the reason it was skipped.
    """

    skipped: list[str] = []
    with tarfile.open(tar_path, "r:*") as tar:
        if _HAS_TAR_FILTER:

            def _filter(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
                try:
                    return tarfile.data_filter(member, path)
                except tarfile.FilterError as e:
                    skipped.append(f"{member.name} ({e})")
                    return None

            tar.extractall(path=destination, filter=_filter)
        else:
            destination_real = os.path.realpath(destination)
            members = []
            for member in tar.getmembers():
                problem = _member_problem(member, destination_real)
                if problem is None:
                    members.append(member)
                else:
                    skipped.append(f"{member.name} ({problem})")

            tar.extractall(path=destination, members=members)  # noqa: S202 - members are checked above.

    if skipped:
        shown = ", ".join(skipped[:5]) + (f", and {len(skipped) - 5} more" if len(skipped) > 5 else "")
        log(f"Warning: skipped {len(skipped)} unsafe member(s) when extracting {tar_path}: {shown}")

    return skipped


def _member_problem(member: tarfile.TarInfo, destination_real: str) -> str | None:
    """Returns why an archive member is unsafe to extract to the destination, if it is."""

    if member.isdev():
        return "special file"

    target = os.path.realpath(os.path.join(destination_real, member.name))
    if not _is_within(target, destination_real):
        return "would be extracted outside of the destination"

    if member.issym():
        link_target = os.path.realpath(os.path.join(os.path.dirname(target), member.linkname))
    elif member.islnk():
        link_target = os.path.realpath(os.path.join(destination_real, member.linkname))
    else:
        return None

    if os.path.isabs(member.linkname) or not _is_within(link_target, destination_real):
        return "links outside of the destination"

    return None


def _is_within(path: str, directory: str) -> bool:
    """Whether `path` is `directory` or located inside of it."""

    return os.path.commonpath([path, directory]) == directory


def _size(size: int) -> str:
    """Formats a size for error messages, exact, as rounding can hide the difference."""

    return f"{format_bytes(size)} ({size:,} bytes)"
