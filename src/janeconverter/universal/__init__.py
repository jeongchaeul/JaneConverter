"""Universal document, data, archive, and font conversion package.

Zero AGPL/GPL bundled dependencies: every family has a pure-Python stdlib
implementation, optional permissive library hooks (PyYAML, openpyxl, fontTools,
py7zr, zstandard), and auto-detected external tools (Pandoc, LibreOffice)
mirroring JaneConverter's Blender detection pattern.
"""

from __future__ import annotations

import importlib.util
import os
from typing import Any, Optional


class UniversalConversionError(ValueError):
    """Raised when a universal conversion cannot be performed."""


from . import archives as _archives  # noqa: E402
from . import data as _data  # noqa: E402
from . import documents as _documents  # noqa: E402
from . import fonts as _fonts  # noqa: E402

UNIVERSAL_FAMILIES = ("documents", "data", "archives", "fonts")

_EXTENSION_ALIASES = {
    "yml": "yaml",
    "ndjson": "jsonl",
    "sqlite3": "sqlite",
    "markdown": "md",
    "htm": "html",
    "xhtml": "html",
    "text": "txt",
    "plain": "txt",
    "rest": "rst",
    "restructuredtext": "rst",
    "tgz": "tar.gz",
    "tbz": "tar.bz2",
    "tbz2": "tar.bz2",
    "txz": "tar.xz",
    "tzst": "tar.zst",
    "tar.zstd": "tar.zst",
    "truetype": "ttf",
    "opentype": "otf",
}

_EXTENSION_FAMILY = {
    "csv": "data",
    "tsv": "data",
    "json": "data",
    "jsonl": "data",
    "ndjson": "data",
    "xml": "data",
    "toml": "data",
    "yaml": "data",
    "yml": "data",
    "xlsx": "data",
    "sqlite": "data",
    "sqlite3": "data",
    "zip": "archives",
    "tar": "archives",
    "tar.gz": "archives",
    "tar.bz2": "archives",
    "tar.xz": "archives",
    "tar.zst": "archives",
    "tar.zstd": "archives",
    "tgz": "archives",
    "tbz": "archives",
    "tbz2": "archives",
    "txz": "archives",
    "tzst": "archives",
    "7z": "archives",
    "md": "documents",
    "markdown": "documents",
    "html": "documents",
    "htm": "documents",
    "xhtml": "documents",
    "txt": "documents",
    "text": "documents",
    "plain": "documents",
    "rst": "documents",
    "rest": "documents",
    "restructuredtext": "documents",
    "rtf": "documents",
    "docx": "documents",
    "odt": "documents",
    "epub": "documents",
    "pdf": "documents",
    "doc": "documents",
    "ppt": "documents",
    "pptx": "documents",
    "ttf": "fonts",
    "otf": "fonts",
    "woff": "fonts",
    "woff2": "fonts",
    "truetype": "fonts",
    "opentype": "fonts",
}

_COMPOUND_SUFFIXES = ("tar.gz", "tar.bz2", "tar.xz", "tar.zst", "tar.zstd")


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _extract_extension(path_or_ext: Any) -> str:
    if path_or_ext is None:
        return ""
    text = str(path_or_ext).strip().lower().replace("\\", "/")
    if not text:
        return ""
    base = text.rsplit("/", 1)[-1]
    for suffix in _COMPOUND_SUFFIXES:
        if base == suffix or base.endswith("." + suffix):
            return suffix
    if "." in base:
        if base.startswith(".") and base.count(".") == 1:
            return base[1:]
        return base.rsplit(".", 1)[-1]
    return base


def detect_universal_family(path_or_ext: Any) -> Optional[str]:
    """Return ``documents``, ``data``, ``archives``, ``fonts``, or None."""
    extension = _extract_extension(path_or_ext)
    if not extension:
        return None
    return _EXTENSION_FAMILY.get(extension)


def _canonical_format(extension: str) -> str:
    return _EXTENSION_ALIASES.get(extension, extension)


def _canonical_source_format(family: str, extension: str) -> str:
    canonical = _canonical_format(extension)
    if family == "data":
        return _data.normalize_data_format(canonical)
    if family == "archives":
        return _archives.normalize_archive_format(canonical)
    if family == "documents":
        return _documents.normalize_document_format(canonical)
    if family == "fonts":
        return _fonts.normalize_font_format(canonical)
    return canonical


def supported_targets_for(source_path_or_ext: Any) -> list[str]:
    """List target formats achievable for the source in this environment."""
    extension = _extract_extension(source_path_or_ext)
    family = detect_universal_family(source_path_or_ext)
    if not family or not extension:
        return []
    try:
        source = _canonical_source_format(family, extension)
    except UniversalConversionError:
        return []
    if family == "data":
        targets = [fmt for fmt in _data.DATA_FORMATS if fmt != source]
        if source == "xlsx" and _documents.detect_libreoffice().get("available"):
            for fmt in ("pdf", "docx", "odt"):
                if fmt not in targets:
                    targets.append(fmt)
        return targets
    if family == "archives":
        if source == "7z" and not _archives.has_py7zr():
            return []
        if source == "tar.zst" and not _archives.has_zstandard():
            return []
        targets = []
        for fmt in _archives.ARCHIVE_FORMATS:
            if fmt == source:
                continue
            if fmt == "7z" and not _archives.has_py7zr():
                continue
            if fmt == "tar.zst" and not _archives.has_zstandard():
                continue
            targets.append(fmt)
        return targets
    if family == "documents":
        return _documents.supported_document_targets(source)
    if family == "fonts":
        support = _fonts.has_fonttools_support()
        if not support.get("fontTools"):
            return []
        return [
            fmt
            for fmt in _fonts.FONT_FORMATS
            if fmt != source and (fmt != "woff2" or support.get("brotli"))
        ]
    return []


def _build_output_path(source_path: str, output_dir: Optional[str], target_ext: str) -> str:
    directory = os.path.abspath(output_dir) if output_dir else os.path.dirname(source_path)
    os.makedirs(directory, exist_ok=True)
    stem = os.path.splitext(os.path.basename(source_path))[0]
    output_path = os.path.join(directory, f"{stem}.{target_ext}")
    if os.path.normcase(os.path.abspath(output_path)) == os.path.normcase(source_path):
        output_path = os.path.join(directory, f"{stem}_converted.{target_ext}")
    return output_path


def convert_universal(
    source_path: str,
    target_format: str,
    output_dir: Optional[str] = None,
    **options: Any,
) -> dict[str, Any]:
    """Convert any supported document, data, archive, or font file."""
    source_path = os.path.abspath(str(source_path))
    if not os.path.isfile(source_path):
        raise UniversalConversionError(f"Source file not found: {source_path}")
    extension = _extract_extension(source_path)
    family = detect_universal_family(source_path)
    if not family:
        raise UniversalConversionError(
            f"Unsupported universal source format: {source_path}"
        )
    target_ext = _extract_extension(target_format)
    if not target_ext:
        raise UniversalConversionError("Target format must not be empty")
    source_format = _canonical_source_format(family, extension)
    canonical_target = _canonical_format(target_ext)
    output_path = _build_output_path(source_path, output_dir, canonical_target)

    try:
        if family == "data":
            data_target: Optional[str]
            try:
                data_target = _data.normalize_data_format(canonical_target)
            except UniversalConversionError:
                data_target = None
            if data_target is not None:
                canonical_target = data_target
                result = _data.convert_data(
                    source_path,
                    data_target,
                    output_path,
                    source_format=source_format,
                    max_bytes=options.get("max_bytes", _data.MAX_DATA_FILE_BYTES),
                )
            elif canonical_target in ("pdf", "docx", "odt"):
                result = _documents.convert_document(
                    source_path,
                    canonical_target,
                    output_path,
                    pandoc_path=options.get("pandoc_path"),
                    soffice_path=options.get("soffice_path"),
                )
            else:
                raise UniversalConversionError(
                    f"Unsupported data target format: {canonical_target}. "
                    f"Supported targets: {', '.join(_data.DATA_FORMATS)}"
                )
        elif family == "archives":
            archive_target = _archives.normalize_archive_format(canonical_target)
            canonical_target = archive_target
            result = _archives.convert_archive(
                source_path,
                archive_target,
                output_path,
                max_files=options.get("max_files", _archives.MAX_ARCHIVE_FILES),
                max_uncompressed_bytes=options.get(
                    "max_uncompressed_bytes", _archives.MAX_UNCOMPRESSED_BYTES
                ),
                max_compression_ratio=options.get(
                    "max_compression_ratio", _archives.MAX_COMPRESSION_RATIO
                ),
            )
        elif family == "documents":
            document_target = _documents.normalize_document_format(canonical_target)
            canonical_target = document_target
            result = _documents.convert_document(
                source_path,
                document_target,
                output_path,
                pandoc_path=options.get("pandoc_path"),
                soffice_path=options.get("soffice_path"),
            )
        elif family == "fonts":
            font_target = _fonts.normalize_font_format(canonical_target)
            canonical_target = font_target
            result = _fonts.convert_font(
                source_path,
                font_target,
                output_path,
                subset_text=options.get("subset_text"),
            )
        else:  # pragma: no cover - guarded by family detection
            raise UniversalConversionError(f"Unsupported universal family: {family}")
    except UniversalConversionError:
        raise
    except OSError as exc:
        raise UniversalConversionError(f"Conversion failed for {source_path}: {exc}") from exc

    if not os.path.isfile(output_path):
        raise UniversalConversionError(
            f"Conversion did not produce an output file: {output_path}"
        )
    return {
        "success": True,
        "family": family,
        "sourcePath": source_path,
        "outputPath": os.path.abspath(output_path),
        "sourceFormat": source_format,
        "targetFormat": canonical_target,
        "backend": result.get("backend", "builtin"),
        "outputSizeBytes": os.path.getsize(output_path),
    }


def batch_convert_universal(
    source_paths: Any,
    target_format: str,
    output_dir: Optional[str] = None,
    **options: Any,
) -> dict[str, Any]:
    """Convert many files to one target format, capturing per-file failures."""
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    succeeded = 0
    for source_path in list(source_paths or []):
        try:
            result = convert_universal(
                source_path, target_format, output_dir=output_dir, **options
            )
            results.append(result)
            succeeded += 1
        except Exception as exc:  # noqa: BLE001 - batch reports per-item failures
            failure = {
                "success": False,
                "sourcePath": os.path.abspath(str(source_path)) if source_path else "",
                "targetFormat": _canonical_format(_extract_extension(target_format)),
                "error": str(exc),
            }
            results.append(failure)
            errors.append(failure)
    total = len(results)
    return {
        "success": len(errors) == 0,
        "total": total,
        "succeeded": succeeded,
        "failed": len(errors),
        "results": results,
        "errors": errors,
    }


def detect_universal_capabilities() -> dict[str, Any]:
    """Report built-in families and optional tool/library availability."""
    pandoc = _documents.detect_pandoc()
    libreoffice = _documents.detect_libreoffice()
    fonttools = _fonts.has_fonttools_support()
    py7zr = _archives.has_py7zr()
    zstandard = _archives.has_zstandard()
    return {
        "families": {
            "data": {
                "builtin": True,
                "formats": list(_data.DATA_FORMATS),
                "optional": {
                    "yaml": _module_available("yaml"),
                    "openpyxl": _module_available("openpyxl"),
                },
            },
            "archives": {
                "builtin": True,
                "formats": list(_archives.ARCHIVE_FORMATS),
                "optional": {
                    "py7zr": py7zr,
                    "zstandard": zstandard,
                },
            },
            "documents": {
                "builtin": True,
                "formats": list(_documents.DOCUMENT_FORMATS),
                "pandoc": pandoc,
                "libreoffice": libreoffice,
            },
            "fonts": {
                "builtin": bool(fonttools.get("fontTools")),
                "formats": list(_fonts.FONT_FORMATS),
                "fontTools": bool(fonttools.get("fontTools")),
                "brotli": bool(fonttools.get("brotli")),
            },
        },
        "builtinFamilies": ["data", "archives", "documents"],
        "pandoc": pandoc,
        "libreoffice": libreoffice,
        "fonttools": fonttools,
        "py7zr": py7zr,
        "zstandard": zstandard,
    }
