"""Font format conversion (ttf, otf, woff, woff2) via optional fontTools.

``fontTools`` (MIT licensed) is the optional permissive backend. WOFF2 output
additionally requires ``brotli``. When those packages are not installed the
module reports the gap clearly instead of importing AGPL/GPL dependencies.
"""

from __future__ import annotations

import importlib.util
import os
from typing import Any, Optional

from . import UniversalConversionError

FONT_FORMATS = ("ttf", "otf", "woff", "woff2")
FONT_FORMAT_ALIASES = {
    "truetype": "ttf",
    "opentype": "otf",
}

_WOFF_FLAVORS: dict[str, Optional[str]] = {
    "ttf": None,
    "otf": None,
    "woff": "woff",
    "woff2": "woff2",
}


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def normalize_font_format(fmt: Any) -> str:
    """Normalize a font format name or extension to a canonical format id."""
    value = str(fmt or "").strip().lower().lstrip(".")
    value = FONT_FORMAT_ALIASES.get(value, value)
    if value not in FONT_FORMATS:
        raise UniversalConversionError(
            f"Unsupported font format: {fmt!r}. Supported formats: {', '.join(FONT_FORMATS)}"
        )
    return value


def has_fonttools_support() -> dict[str, Any]:
    """Report whether fontTools and brotli are installed for font conversion."""
    fonttools = _module_available("fontTools")
    brotli = _module_available("brotli")
    return {
        "fontTools": fonttools,
        "brotli": brotli,
        "ttf": fonttools,
        "otf": fonttools,
        "woff": fonttools,
        "woff2": fonttools and brotli,
    }


def convert_font(
    source_path: str,
    target_format: str,
    output_path: Optional[str] = None,
    subset_text: Optional[str] = None,
) -> dict[str, Any]:
    """Convert a font between ttf, otf, woff, and woff2 using fontTools."""
    if not os.path.isfile(source_path):
        raise UniversalConversionError(f"Source font not found: {source_path}")
    target = normalize_font_format(target_format)
    source_format = normalize_font_format(os.path.splitext(source_path)[1] or source_path)

    support = has_fonttools_support()
    if not support.get("fontTools"):
        raise UniversalConversionError(
            "Font conversion requires the optional 'fonttools' package. "
            "Install it with: pip install fonttools"
        )
    if target == "woff2" and not support.get("brotli"):
        raise UniversalConversionError(
            "WOFF2 font output requires the optional 'brotli' package. "
            "Install it with: pip install brotli"
        )

    if output_path is None:
        output_path = os.path.splitext(source_path)[0] + "." + target
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    try:
        from fontTools.ttLib import TTFont  # type: ignore[import-not-found]
    except ImportError as exc:
        raise UniversalConversionError(
            "Font conversion requires the optional 'fonttools' package. "
            "Install it with: pip install fonttools"
        ) from exc

    font = None
    try:
        font = TTFont(source_path)
        if target == "ttf" and getattr(font, "sfntVersion", "") == "OTTO":
            raise UniversalConversionError(
                "Converting CFF (OTF) outlines to TrueType (TTF) requires an external "
                "converter such as FontForge. Convert to otf, woff, or woff2 instead."
            )
        if subset_text:
            try:
                from fontTools import subset as font_subset  # type: ignore[import-not-found]
            except ImportError as exc:
                raise UniversalConversionError(
                    "Font subsetting requires the optional 'fonttools' package. "
                    "Install it with: pip install fonttools"
                ) from exc
            options = font_subset.Options()
            subsetter = font_subset.Subsetter(options=options)
            subsetter.populate(text=subset_text)
            subsetter.subset(font)
        font.flavor = _WOFF_FLAVORS[target]
        font.save(output_path)
    except UniversalConversionError:
        raise
    except Exception as exc:
        raise UniversalConversionError(
            f"Font conversion failed ({source_format} -> {target}): {exc}"
        ) from exc
    finally:
        if font is not None:
            try:
                font.close()
            except Exception:
                pass

    if not os.path.isfile(output_path):
        raise UniversalConversionError(f"Font conversion did not produce an output file: {output_path}")
    return {
        "outputPath": output_path,
        "sourceFormat": source_format,
        "targetFormat": target,
        "backend": "fonttools",
        "subsetted": bool(subset_text),
        "outputSizeBytes": os.path.getsize(output_path),
    }
