"""Safe cross-format archive repacking (zip, tar, tar.gz/bz2/xz/zst, 7z).

All archive operations enforce strict path-traversal (zip-slip), link/device,
member-count, uncompressed-size, and compression-ratio guards before writing
anything outside the staging directory.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile
from typing import Any, Optional

from . import UniversalConversionError

MAX_ARCHIVE_FILES = 10_000
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100.0
MAX_MEMBER_PATH_LENGTH = 4096

ARCHIVE_FORMATS = ("zip", "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst", "7z")

ARCHIVE_FORMAT_ALIASES = {
    "tgz": "tar.gz",
    "tbz": "tar.bz2",
    "tbz2": "tar.bz2",
    "txz": "tar.xz",
    "tzst": "tar.zst",
    "tar.zstd": "tar.zst",
}

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CHUNK_SIZE = 64 * 1024


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def has_py7zr() -> bool:
    return _module_available("py7zr")


def has_zstandard() -> bool:
    return _module_available("zstandard")


def normalize_archive_format(fmt: Any) -> str:
    """Normalize an archive format name or extension to a canonical format id."""
    value = str(fmt or "").strip().lower().lstrip(".")
    value = ARCHIVE_FORMAT_ALIASES.get(value, value)
    if value not in ARCHIVE_FORMATS:
        raise UniversalConversionError(
            f"Unsupported archive format: {fmt!r}. Supported formats: {', '.join(ARCHIVE_FORMATS)}"
        )
    return value


def detect_archive_format(path_or_ext: Any) -> Optional[str]:
    """Detect an archive format from a path or extension, or return None."""
    text = str(path_or_ext or "").strip().lower().replace("\\", "/")
    if not text:
        return None
    base = text.rsplit("/", 1)[-1]
    for suffix in ("tar.gz", "tar.bz2", "tar.xz", "tar.zst"):
        if base == suffix or base.endswith("." + suffix):
            return suffix
    ext = base.rsplit(".", 1)[-1] if "." in base else base
    ext = ARCHIVE_FORMAT_ALIASES.get(ext, ext)
    if ext in ARCHIVE_FORMATS:
        return ext
    return None


def _require_py7zr() -> Any:
    try:
        import py7zr  # type: ignore[import-not-found]
    except ImportError as exc:
        raise UniversalConversionError(
            "7z archive support requires the optional 'py7zr' package. "
            "Install it with: pip install py7zr"
        ) from exc
    return py7zr


def _require_zstandard() -> Any:
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError as exc:
        raise UniversalConversionError(
            "tar.zst archive support requires the optional 'zstandard' package. "
            "Install it with: pip install zstandard"
        ) from exc
    return zstandard


def validate_member_path(name: str, staging_root: Optional[str] = None) -> str:
    """Validate an archive member name and return a safe relative POSIX path.

    Rejects absolute paths, drive prefixes, ``..`` components, control
    characters, Windows alternate data stream colons, and any path that would
    resolve outside ``staging_root``.
    """
    if not isinstance(name, str) or not name or not name.strip():
        raise UniversalConversionError("Archive contains an empty member name")
    if "\x00" in name:
        raise UniversalConversionError("Archive member name contains a NUL byte")
    if len(name) > MAX_MEMBER_PATH_LENGTH:
        raise UniversalConversionError(f"Archive member path is too long ({len(name)} characters)")
    raw = name.replace("\\", "/")
    if raw.startswith("/") or raw.startswith("//") or _WINDOWS_DRIVE_RE.match(raw):
        raise UniversalConversionError(f"Archive member uses an absolute path: {name!r}")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise UniversalConversionError(f"Archive member escapes the archive root: {name!r}")
        if ":" in part:
            raise UniversalConversionError(
                f"Archive member contains an unsafe ':' path component: {name!r}"
            )
        if any(ord(char) < 32 for char in part):
            raise UniversalConversionError(
                f"Archive member contains control characters: {name!r}"
            )
        parts.append(part)
    if not parts:
        raise UniversalConversionError(f"Archive member has no usable path: {name!r}")
    relative = "/".join(parts)
    if staging_root:
        root = os.path.realpath(os.path.abspath(staging_root))
        target = os.path.realpath(os.path.join(root, *parts))
        try:
            common = os.path.commonpath([root, target])
        except ValueError as exc:
            raise UniversalConversionError(
                f"Archive member escapes the staging root: {name!r}"
            ) from exc
        if os.path.normcase(common) != os.path.normcase(root):
            raise UniversalConversionError(f"Archive member escapes the staging root: {name!r}")
    return relative


def _check_zip_member_type(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    if mode:
        file_type = stat.S_IFMT(mode)
        if file_type == stat.S_IFLNK:
            raise UniversalConversionError(
                f"Archive contains a symbolic link: {info.filename!r}"
            )
        if file_type in (stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK):
            raise UniversalConversionError(
                f"Archive contains a device or special file: {info.filename!r}"
            )
        if file_type == stat.S_IFDIR:
            return True
    return info.is_dir() or info.filename.replace("\\", "/").endswith("/")


def _check_tar_member_type(member: tarfile.TarInfo) -> bool:
    if member.issym():
        raise UniversalConversionError(
            f"Archive contains a symbolic link: {member.name!r}"
        )
    if member.islnk():
        raise UniversalConversionError(f"Archive contains a hard link: {member.name!r}")
    if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
        raise UniversalConversionError(
            f"Archive contains a device or special file: {member.name!r}"
        )
    return member.isdir()


def _check_ratio(size: int, compressed: int, max_ratio: Optional[float], name: str) -> None:
    if max_ratio is None or size <= 0:
        return
    ratio = (size / compressed) if compressed > 0 else float("inf")
    if ratio > max_ratio:
        shown = "inf" if ratio == float("inf") else f"{ratio:.1f}x"
        raise UniversalConversionError(
            f"Archive member exceeds the maximum compression ratio "
            f"({shown} > {max_ratio}x): {name!r}"
        )


def _check_total_ratio(total: int, compressed_total: int, max_ratio: Optional[float]) -> None:
    if max_ratio is None or total <= 0:
        return
    ratio = total / max(compressed_total, 1)
    if ratio > max_ratio:
        raise UniversalConversionError(
            f"Archive exceeds the maximum compression ratio "
            f"({ratio:.1f}x > {max_ratio}x); possible decompression bomb"
        )


def _extract_zip(
    source_path: str,
    staging_root: str,
    max_files: int,
    max_uncompressed_bytes: int,
    max_ratio: Optional[float],
) -> tuple[list[str], int]:
    compressed_total = os.path.getsize(source_path)
    count = 0
    total = 0
    files: list[str] = []
    try:
        with zipfile.ZipFile(source_path) as archive:
            for info in archive.infolist():
                name = info.filename
                relative = validate_member_path(name, staging_root)
                count += 1
                if count > max_files:
                    raise UniversalConversionError(
                        f"Archive contains more than the maximum allowed {max_files} entries"
                    )
                if _check_zip_member_type(info):
                    os.makedirs(os.path.join(staging_root, *relative.split("/")), exist_ok=True)
                    continue
                size = max(int(info.file_size or 0), 0)
                total += size
                if total > max_uncompressed_bytes:
                    raise UniversalConversionError(
                        f"Archive exceeds the maximum uncompressed size of {max_uncompressed_bytes} bytes"
                    )
                _check_ratio(size, int(info.compress_size or 0), max_ratio, name)
                target_path = os.path.join(staging_root, *relative.split("/"))
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                written = 0
                with archive.open(info) as source, open(target_path, "wb") as destination:
                    while True:
                        chunk = source.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > size or (total - size + written) > max_uncompressed_bytes:
                            raise UniversalConversionError(
                                f"Archive exceeds the maximum uncompressed size of "
                                f"{max_uncompressed_bytes} bytes"
                            )
                        destination.write(chunk)
                files.append(relative)
    except UniversalConversionError:
        raise
    except (zipfile.BadZipFile, RuntimeError, OSError, ValueError) as exc:
        raise UniversalConversionError(f"Failed to read ZIP archive {source_path}: {exc}") from exc
    _check_total_ratio(total, compressed_total, max_ratio)
    return files, total


def _extract_tar(
    source_path: str,
    staging_root: str,
    max_files: int,
    max_uncompressed_bytes: int,
    max_ratio: Optional[float],
    compressed_total: Optional[int] = None,
) -> tuple[list[str], int]:
    if compressed_total is None:
        compressed_total = os.path.getsize(source_path)
    count = 0
    total = 0
    files: list[str] = []
    try:
        with tarfile.open(source_path, "r:*") as archive:
            for member in archive:
                relative = validate_member_path(member.name, staging_root)
                count += 1
                if count > max_files:
                    raise UniversalConversionError(
                        f"Archive contains more than the maximum allowed {max_files} entries"
                    )
                if _check_tar_member_type(member):
                    os.makedirs(os.path.join(staging_root, *relative.split("/")), exist_ok=True)
                    continue
                if not member.isfile():
                    raise UniversalConversionError(
                        f"Archive contains an unsupported member type: {member.name!r}"
                    )
                size = max(int(member.size or 0), 0)
                total += size
                if total > max_uncompressed_bytes:
                    raise UniversalConversionError(
                        f"Archive exceeds the maximum uncompressed size of {max_uncompressed_bytes} bytes"
                    )
                target_path = os.path.join(staging_root, *relative.split("/"))
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise UniversalConversionError(
                        f"Archive member cannot be read: {member.name!r}"
                    )
                written = 0
                with source, open(target_path, "wb") as destination:
                    while True:
                        chunk = source.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > size or written > max_uncompressed_bytes:
                            raise UniversalConversionError(
                                f"Archive exceeds the maximum uncompressed size of "
                                f"{max_uncompressed_bytes} bytes"
                            )
                        destination.write(chunk)
                files.append(relative)
    except UniversalConversionError:
        raise
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise UniversalConversionError(f"Failed to read TAR archive {source_path}: {exc}") from exc
    _check_total_ratio(total, compressed_total, max_ratio)
    return files, total


def _decompress_zstd(source_path: str, destination_path: str, max_bytes: int, max_ratio: Optional[float]) -> None:
    zstandard = _require_zstandard()
    compressed_total = max(os.path.getsize(source_path), 1)
    written = 0
    try:
        with open(source_path, "rb") as source, open(destination_path, "wb") as destination:
            decompressor = zstandard.ZstdDecompressor()
            with decompressor.stream_reader(source) as reader:
                while True:
                    chunk = reader.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise UniversalConversionError(
                            f"Archive exceeds the maximum uncompressed size of {max_bytes} bytes"
                        )
                    if max_ratio is not None and written / compressed_total > max_ratio:
                        raise UniversalConversionError(
                            f"Archive exceeds the maximum compression ratio "
                            f"({written / compressed_total:.1f}x > {max_ratio}x); possible decompression bomb"
                        )
                    destination.write(chunk)
    except UniversalConversionError:
        raise
    except Exception as exc:
        raise UniversalConversionError(f"Failed to decompress tar.zst archive {source_path}: {exc}") from exc


def _extract_7z(
    source_path: str,
    staging_root: str,
    max_files: int,
    max_uncompressed_bytes: int,
    max_ratio: Optional[float],
) -> tuple[list[str], int]:
    py7zr = _require_py7zr()
    compressed_total = max(os.path.getsize(source_path), 1)
    count = 0
    total = 0
    try:
        with py7zr.SevenZipFile(source_path, "r") as archive:
            for info in archive.list():
                name = info.filename
                relative = validate_member_path(name, staging_root)
                count += 1
                if count > max_files:
                    raise UniversalConversionError(
                        f"Archive contains more than the maximum allowed {max_files} entries"
                    )
                if getattr(info, "is_symlink", False):
                    raise UniversalConversionError(
                        f"Archive contains a symbolic link: {name!r}"
                    )
                if getattr(info, "is_directory", False):
                    os.makedirs(os.path.join(staging_root, *relative.split("/")), exist_ok=True)
                    continue
                size = int(getattr(info, "uncompressed", 0) or 0)
                total += size
                if total > max_uncompressed_bytes:
                    raise UniversalConversionError(
                        f"Archive exceeds the maximum uncompressed size of {max_uncompressed_bytes} bytes"
                    )
            _check_total_ratio(total, compressed_total, max_ratio)
            extract_all = getattr(archive, "extractall", None) or getattr(archive, "extract")
            extract_all(path=staging_root)
    except UniversalConversionError:
        raise
    except Exception as exc:
        raise UniversalConversionError(f"Failed to read 7z archive {source_path}: {exc}") from exc
    files: list[str] = []
    actual_total = 0
    for dirpath, dirnames, filenames in os.walk(staging_root, followlinks=False):
        for dirname in dirnames:
            if os.path.islink(os.path.join(dirpath, dirname)):
                raise UniversalConversionError(
                    f"Archive contains a symbolic link: {dirname!r}"
                )
        for filename in filenames:
            full_path = os.path.join(dirpath, filename)
            if os.path.islink(full_path):
                raise UniversalConversionError(
                    f"Archive contains a symbolic link: {filename!r}"
                )
            actual_total += os.path.getsize(full_path)
            if actual_total > max_uncompressed_bytes:
                raise UniversalConversionError(
                    f"Archive exceeds the maximum uncompressed size of {max_uncompressed_bytes} bytes"
                )
            files.append(os.path.relpath(full_path, staging_root).replace(os.sep, "/"))
    return files, actual_total


def _repack_staging(staging_root: str, files: list[str], target_format: str, output_path: str) -> None:
    if target_format == "zip":
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for relative in files:
                source_path = os.path.join(staging_root, *relative.split("/"))
                archive.write(source_path, arcname=relative)
        return
    if target_format in ("tar", "tar.gz", "tar.bz2", "tar.xz"):
        mode = {
            "tar": "w",
            "tar.gz": "w:gz",
            "tar.bz2": "w:bz2",
            "tar.xz": "w:xz",
        }[target_format]
        with tarfile.open(output_path, mode) as archive:
            for relative in files:
                source_path = os.path.join(staging_root, *relative.split("/"))
                archive.add(source_path, arcname=relative, recursive=False)
        return
    if target_format == "tar.zst":
        zstandard = _require_zstandard()
        tar_tmp = output_path + ".tar.tmp"
        try:
            with tarfile.open(tar_tmp, "w") as archive:
                for relative in files:
                    source_path = os.path.join(staging_root, *relative.split("/"))
                    archive.add(source_path, arcname=relative, recursive=False)
            with open(tar_tmp, "rb") as source, open(output_path, "wb") as destination:
                zstandard.ZstdCompressor().copy_stream(source, destination)
        finally:
            if os.path.exists(tar_tmp):
                os.remove(tar_tmp)
        return
    if target_format == "7z":
        py7zr = _require_py7zr()
        with py7zr.SevenZipFile(output_path, "w") as archive:
            for relative in files:
                source_path = os.path.join(staging_root, *relative.split("/"))
                archive.write(source_path, arcname=relative)
        return
    raise UniversalConversionError(f"Unsupported archive target format: {target_format}")


def convert_archive(
    source_path: str,
    target_format: str,
    output_path: str,
    max_files: int = MAX_ARCHIVE_FILES,
    max_uncompressed_bytes: int = MAX_UNCOMPRESSED_BYTES,
    max_compression_ratio: Optional[float] = MAX_COMPRESSION_RATIO,
) -> dict[str, Any]:
    """Safely repack an archive from its current format into ``target_format``."""
    if not os.path.isfile(source_path):
        raise UniversalConversionError(f"Source archive not found: {source_path}")
    source_format = detect_archive_format(source_path)
    if not source_format:
        raise UniversalConversionError(f"Unsupported archive source format: {source_path}")
    target = normalize_archive_format(target_format)
    if target == "7z":
        _require_py7zr()
    elif target == "tar.zst":
        _require_zstandard()
    if source_format == "7z":
        _require_py7zr()
    elif source_format == "tar.zst":
        _require_zstandard()
    if max_files is None or max_files < 0:
        raise UniversalConversionError("max_files must be a non-negative integer")
    if max_uncompressed_bytes is None or max_uncompressed_bytes < 0:
        raise UniversalConversionError("max_uncompressed_bytes must be a non-negative integer")

    work_root = tempfile.mkdtemp(prefix="janeconverter-archive-")
    staging_root = work_root
    temp_output = output_path + ".tmp"
    try:
        if source_format == "zip":
            files, total = _extract_zip(
                source_path, staging_root, max_files, max_uncompressed_bytes, max_compression_ratio
            )
        elif source_format == "tar.zst":
            decompressed_path = os.path.join(work_root, "_source.tar")
            tar_overhead = max_files * 2048 + 1024 * 1024
            _decompress_zstd(
                source_path,
                decompressed_path,
                max_uncompressed_bytes + tar_overhead,
                max_compression_ratio,
            )
            staging_root = os.path.join(work_root, "_extract")
            os.makedirs(staging_root, exist_ok=True)
            files, total = _extract_tar(
                decompressed_path,
                staging_root,
                max_files,
                max_uncompressed_bytes,
                max_compression_ratio,
                compressed_total=os.path.getsize(source_path),
            )
            if os.path.exists(decompressed_path):
                os.remove(decompressed_path)
        elif source_format == "7z":
            files, total = _extract_7z(
                source_path, staging_root, max_files, max_uncompressed_bytes, max_compression_ratio
            )
        else:
            files, total = _extract_tar(
                source_path, staging_root, max_files, max_uncompressed_bytes, max_compression_ratio
            )

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        if os.path.exists(temp_output):
            os.remove(temp_output)
        _repack_staging(staging_root, files, target, temp_output)
        os.replace(temp_output, output_path)
    except UniversalConversionError:
        raise
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise UniversalConversionError(f"Archive conversion failed: {exc}") from exc
    finally:
        if os.path.exists(temp_output):
            try:
                os.remove(temp_output)
            except OSError:
                pass
        shutil.rmtree(work_root, ignore_errors=True)
    return {
        "outputPath": output_path,
        "sourceFormat": source_format,
        "targetFormat": target,
        "fileCount": len(files),
        "uncompressedBytes": total,
        "backend": "stdlib",
    }
