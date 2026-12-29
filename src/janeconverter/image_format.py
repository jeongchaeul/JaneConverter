"""Convert captured and local still images to common raster formats."""

from __future__ import annotations

import copy
import functools
import os
import re
import shutil
import sys
import tempfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import Image


_FORMATS = {
    "jpg": ("JPEG", ".jpg"),
    "jpeg": ("JPEG", ".jpeg"),
    "jfif": ("JPEG", ".jfif"),
    "png": ("PNG", ".png"),
    "webp": ("WEBP", ".webp"),
    "bmp": ("BMP", ".bmp"),
    "tif": ("TIFF", ".tif"),
    "tiff": ("TIFF", ".tiff"),
    "gif": ("GIF", ".gif"),
    "ico": ("ICO", ".ico"),
    "tga": ("TGA", ".tga"),
    "ppm": ("PPM", ".ppm"),
    "pgm": ("PPM", ".pgm"),
    "pbm": ("PPM", ".pbm"),
    "avif": ("AVIF", ".avif"),
    "heic": ("HEIF", ".heic"),
    "heif": ("HEIF", ".heif"),
    "jxl": ("JXL", ".jxl"),
    "pdf": ("PDF", ".pdf"),
}
_IMAGE_QUALITY = {"best": 95, "high": 90, "balanced": 80, "small": 65}
_ANIMATED_FORMATS = {"GIF", "PNG", "TIFF", "WEBP"}
_ICC_SAVE_FORMATS = {"JPEG", "PNG", "TIFF", "WEBP", "AVIF", "HEIF", "JXL"}
_RAW_EXTENSIONS = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf"}
_STRIP_METADATA_KEYS = {
    "exif",
    "xmp",
    "xml:com.adobe.xmp",
    "photoshop",
    "iptc",
    "comment",
    "adobe",
    "adobe_transform",
    "gps",
    "gpsinfo",
    "exif_transpose",
    "jfif",
    "jfif_version",
    "jfif_unit",
    "jfif_density",
    "title",
    "author",
    "description",
    "creation time",
    "software",
    "disclaimer",
    "warning",
    "source",
    "copyright",
    "artist",
}
_RESIZE_PATTERN = re.compile(
    r"^\s*(\d+)\s*[xX\u00d7]\s*(\d+)\s*(?::\s*(fit|fill|exact))?\s*$",
    re.IGNORECASE,
)
MAX_ANIMATION_FRAMES = 500


def _has_alpha(image: Image.Image) -> bool:
    if "A" in image.getbands():
        return image.getchannel("A").getextrema()[0] < 255
    return "transparency" in image.info


def _prepare_frame(image: Image.Image, target_format: str, extension: str) -> Image.Image:
    from PIL import Image

    alpha = _has_alpha(image)
    if target_format == "JPEG":
        if not alpha:
            return image if image.mode == "RGB" else image.convert("RGB")
        if image.mode == "CMYK":
            return image.convert("RGB")
        rgba = image.convert("RGBA")
        try:
            output = Image.new("RGB", rgba.size, "white")
            output.paste(rgba, mask=rgba.getchannel("A"))
            return output
        finally:
            rgba.close()
    if target_format == "PDF":
        if alpha:
            rgba = image.convert("RGBA")
            try:
                output = Image.new("RGB", rgba.size, "white")
                output.paste(rgba, mask=rgba.getchannel("A"))
                return output
            finally:
                rgba.close()
        return image if image.mode == "RGB" else image.convert("RGB")
    if target_format in ("AVIF", "HEIF", "JXL"):
        if alpha:
            return image if image.mode == "RGBA" else image.convert("RGBA")
        if image.mode in ("L", "RGB"):
            return image
        return image.convert("RGB")
    if extension == ".pgm":
        return image.convert("L")
    if extension == ".pbm":
        return image.convert("1")
    if extension == ".ppm":
        return image.convert("RGB")
    if target_format == "GIF":
        rgba = image.convert("RGBA")
        palette_mode = getattr(getattr(Image, "Palette", Image), "ADAPTIVE", 1)
        output = rgba.convert("P", palette=palette_mode, colors=255)
        if _has_alpha(rgba):
            transparency = rgba.getchannel("A").point(lambda value: 255 if value <= 128 else 0)
            output.paste(255, mask=transparency)
            output.info["transparency"] = 255
        return output
    if target_format == "ICO":
        output = image.convert("RGBA")
        output.thumbnail((256, 256), Image.Resampling.LANCZOS)
        return output
    if target_format in ("BMP", "TGA"):
        return image.convert("RGBA" if alpha else "RGB")
    if target_format == "WEBP":
        return image.convert("RGBA" if alpha else "RGB")
    if target_format == "PNG":
        if alpha:
            return image.convert("RGBA")
        if image.mode in ("1", "L", "LA", "P", "RGB", "I", "I;16"):
            return image
        return image.convert("RGB")
    if target_format == "TIFF":
        return image
    return image.convert("RGB")


def _resolve_quality(quality: str | int | None) -> tuple[int, bool]:
    """Return (1..100 quality value, whether the caller gave an explicit number)."""
    if isinstance(quality, bool):
        return _IMAGE_QUALITY["best"], False
    if isinstance(quality, (int, float)):
        return max(1, min(100, int(round(quality)))), True
    text = str(quality if quality is not None else "").strip().lower()
    if text in _IMAGE_QUALITY:
        return _IMAGE_QUALITY[text], False
    try:
        value = int(float(text))
    except (TypeError, ValueError):
        return _IMAGE_QUALITY["best"], False
    return max(1, min(100, value)), True


def _parse_resize(resize: str | None) -> tuple[int, int, str] | None:
    if resize is None:
        return None
    text = str(resize).strip()
    if not text:
        return None
    match = _RESIZE_PATTERN.match(text)
    if not match:
        raise ValueError(
            f"Invalid resize value: {resize!r}. Use WxH or WxH:fit, WxH:fill, WxH:exact "
            "(for example 1920x1080 or 512x512:fill)."
        )
    width = int(match.group(1))
    height = int(match.group(2))
    if width < 1 or height < 1:
        raise ValueError(f"Resize dimensions must be positive: {resize!r}")
    mode = (match.group(3) or "fit").lower()
    return width, height, mode


def _apply_resize(image: Image.Image, spec: tuple[int, int, str]) -> Image.Image:
    from PIL import Image, ImageOps

    width, height, mode = spec
    if image.size == (width, height):
        return image
    resample = Image.Resampling.LANCZOS
    if mode == "fit":
        return ImageOps.contain(image, (width, height), method=resample)
    if mode == "fill":
        return ImageOps.fit(image, (width, height), method=resample, centering=(0.5, 0.5))
    return image.resize((width, height), resample)


def _strip_frame_metadata(image: Image.Image) -> None:
    info = getattr(image, "info", None)
    if not isinstance(info, dict):
        return
    for key in list(info.keys()):
        lowered = str(key).lower()
        if lowered == "icc_profile":
            continue
        if (
            lowered in _STRIP_METADATA_KEYS
            or "exif" in lowered
            or "xmp" in lowered
            or "gps" in lowered
        ):
            info.pop(key, None)


def _probe_optional_module(name: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _unavailable_error(format_label: str, detail: str) -> ValueError:
    """Return the missing-codec error without pip hints inside frozen builds."""
    if getattr(sys, "frozen", False):
        return ValueError(f"{format_label} is unavailable in this build.")
    return ValueError(detail)


def _find_resvg() -> str:
    try:
        return shutil.which("resvg") or ""
    except Exception:
        return ""


def _ensure_optional_pillow_plugins() -> dict:
    """Try to register optional Pillow codecs without failing when they are absent."""
    flags = {"pillow_avif": False, "pillow_heif": False, "pillow_jxl": False}
    try:
        import pillow_heif
    except Exception:
        pillow_heif = None
    if pillow_heif is not None:
        try:
            register = getattr(pillow_heif, "register_heif_opener", None)
            if callable(register):
                register()
                flags["pillow_heif"] = True
            register_avif = getattr(pillow_heif, "register_avif_opener", None)
            if callable(register_avif):
                try:
                    register_avif()
                except Exception:
                    pass
        except Exception:
            pass
    try:
        import pillow_avif
    except Exception:
        pillow_avif = None
    if pillow_avif is not None:
        flags["pillow_avif"] = True
        try:
            register = getattr(pillow_avif, "register_avif_opener", None)
            if callable(register):
                register()
        except Exception:
            pass
    try:
        import pillow_jxl
    except Exception:
        pillow_jxl = None
    if pillow_jxl is not None:
        flags["pillow_jxl"] = True
        try:
            register = getattr(pillow_jxl, "register_jxl_opener", None)
            if callable(register):
                register()
        except Exception:
            pass
    return flags


def _pillow_save_formats() -> set[str]:
    from PIL import Image

    Image.init()
    return set(Image.SAVE.keys())


def _can_save_with_pillow(pillow_format: str) -> bool:
    _ensure_optional_pillow_plugins()
    return pillow_format.upper() in _pillow_save_formats()


def _has_token(text: str, token: str) -> bool:
    return re.search(
        rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])",
        text,
    ) is not None


def _probe_ffmpeg_capabilities() -> dict:
    result = {
        "available": False,
        "avif": False,
        "avif_encoder": "",
        "jxl": False,
        "svg": False,
    }
    try:
        from .binaries import get_ffmpeg_binary, run_subprocess_binary
    except Exception:
        return result
    try:
        ffmpeg_bin = get_ffmpeg_binary()
    except Exception:
        return result
    if not ffmpeg_bin:
        return result
    try:
        code, stdout, stderr = run_subprocess_binary(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            timeout=8,
        )
    except Exception:
        return result
    if code != 0:
        return result
    result["available"] = True
    encoders_text = f"{stdout}\n{stderr}".lower()
    for candidate in ("libsvtav1", "libaom-av1", "librav1e"):
        if _has_token(encoders_text, candidate):
            result["avif"] = True
            result["avif_encoder"] = candidate
            break
    if _has_token(encoders_text, "libjxl") or _has_token(encoders_text, "libjxl_anim"):
        result["jxl"] = True
    try:
        decode_code, decode_out, decode_err = run_subprocess_binary(
            [ffmpeg_bin, "-hide_banner", "-decoders"],
            timeout=8,
        )
        if decode_code == 0:
            decoders_text = f"{decode_out}\n{decode_err}".lower()
            result["svg"] = _has_token(decoders_text, "svg") or _has_token(
                decoders_text, "librsvg"
            )
    except Exception:
        pass
    return result


@functools.lru_cache(maxsize=1)
def _detect_image_capabilities_cached() -> dict:
    plugin_flags = _ensure_optional_pillow_plugins()
    save_formats = _pillow_save_formats()
    pillow_avif = "AVIF" in save_formats
    pillow_heif = "HEIF" in save_formats
    pillow_jxl = "JXL" in save_formats
    ffmpeg = _probe_ffmpeg_capabilities()
    rawpy_available = _probe_optional_module("rawpy")
    cairosvg_available = _probe_optional_module("cairosvg")
    resvg_py_available = _probe_optional_module("resvg_py")
    resvg_path = _find_resvg()
    backends = {
        "pillow_avif": bool(pillow_avif),
        "pillow_heif": bool(pillow_heif),
        "pillow_jxl": bool(pillow_jxl),
        "pillow_heif_plugin": bool(plugin_flags.get("pillow_heif")),
        "pillow_avif_plugin": bool(plugin_flags.get("pillow_avif")),
        "pillow_jxl_plugin": bool(plugin_flags.get("pillow_jxl")),
        "ffmpeg": bool(ffmpeg.get("available")),
        "ffmpeg_avif": bool(ffmpeg.get("avif")),
        "ffmpeg_avif_encoder": str(ffmpeg.get("avif_encoder") or ""),
        "ffmpeg_jxl": bool(ffmpeg.get("jxl")),
        "ffmpeg_svg": bool(ffmpeg.get("svg")),
        "rawpy": bool(rawpy_available),
        "cairosvg": bool(cairosvg_available),
        "resvg_py": bool(resvg_py_available),
        "resvg": str(resvg_path or ""),
    }
    return {
        "avif": bool(pillow_avif or ffmpeg.get("avif")),
        "heic": bool(pillow_heif),
        "jxl": bool(pillow_jxl),
        "pdf": True,
        "svg": bool(
            resvg_py_available or cairosvg_available or resvg_path or ffmpeg.get("svg")
        ),
        "raw": bool(rawpy_available or ffmpeg.get("available")),
        "backends": backends,
    }


def detect_image_capabilities() -> dict:
    """Return cached capability flags for next-gen image formats and input decoders."""
    return copy.deepcopy(_detect_image_capabilities_cached())


detect_image_capabilities.cache_clear = _detect_image_capabilities_cached.cache_clear  # type: ignore[attr-defined]


def _resolve_ffmpeg_avif_encoder() -> str:
    caps = _probe_ffmpeg_capabilities()
    if caps.get("avif"):
        return str(caps.get("avif_encoder") or "libaom-av1")
    return ""


def _run_ffmpeg_frame_decode(image_path: str, dest_png: str) -> bool:
    try:
        from .binaries import get_ffmpeg_binary, run_subprocess_binary

        ffmpeg_bin = get_ffmpeg_binary()
        if not ffmpeg_bin:
            return False
        try:
            os.remove(dest_png)
        except OSError:
            pass
        code, _stdout, _stderr = run_subprocess_binary(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                image_path,
                "-frames:v",
                "1",
                "-f",
                "image2",
                dest_png,
            ],
            timeout=120,
        )
        return code == 0 and os.path.isfile(dest_png) and os.path.getsize(dest_png) > 0
    except Exception:
        return False


def _decode_raw_to_png(image_path: str, dest_png: str) -> str:
    if _probe_optional_module("rawpy"):
        try:
            import rawpy
            from PIL import Image

            with rawpy.imread(image_path) as raw:
                rgb = raw.postprocess(use_camera_wb=True)
            decoded = Image.fromarray(rgb)
            try:
                decoded.save(dest_png, format="PNG")
            finally:
                decoded.close()
            if os.path.isfile(dest_png) and os.path.getsize(dest_png) > 0:
                return dest_png
        except Exception:
            pass
    if _run_ffmpeg_frame_decode(image_path, dest_png):
        return dest_png
    raise _unavailable_error(
        "Camera RAW decoding",
        "Camera RAW input requires the optional 'rawpy' package or FFmpeg. "
        "Install rawpy (pip install rawpy) or make FFmpeg available to decode RAW files.",
    )


def _rasterize_svg_with_resvg_py(image_path: str, dest_png: str) -> str:
    """Rasterize SVG to PNG through the zero-DLL resvg_py extension."""
    try:
        import resvg_py
    except Exception:
        return ""
    try:
        png_bytes = resvg_py.svg_to_bytes(svg_path=image_path)
        if not isinstance(png_bytes, (bytes, bytearray)):
            return ""
        png_bytes = bytes(png_bytes)
        if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return ""
        with open(dest_png, "wb") as handle:
            handle.write(png_bytes)
        if os.path.isfile(dest_png) and os.path.getsize(dest_png) > 0:
            return dest_png
    except Exception:
        return ""
    return ""


def _register_svg_pillow_opener() -> None:
    """Teach Pillow to identify SVG inputs through the bundled resvg_py rasterizer.

    The converter sniffs local image sources with ``PIL.Image.open`` before it
    routes them to :func:`convert_image_format`. Registering an SVG opener keeps
    vector sources on the still-image path instead of asking FFmpeg to decode a
    format its build usually cannot read.
    """
    if not _probe_optional_module("resvg_py"):
        return
    try:
        from PIL import Image
    except Exception:
        return
    if "SVG" in getattr(Image, "OPEN", {}):
        return

    def _accept(prefix: bytes) -> bool:
        marker = bytes(prefix[:64]).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        return (
            marker.startswith(b"<svg")
            or marker.startswith(b"<?xml")
            or marker.startswith(b"<!doctype svg")
        )

    def _open(fp, filename):
        try:
            import io

            import resvg_py

            payload = fp.read()
            text = (
                payload.decode("utf-8", errors="replace")
                if isinstance(payload, (bytes, bytearray))
                else str(payload)
            )
            png_bytes = resvg_py.svg_to_bytes(svg_string=text)
            if not isinstance(png_bytes, (bytes, bytearray)):
                raise SyntaxError("SVG rasterization returned no PNG bytes.")
            png_bytes = bytes(png_bytes)
            if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                raise SyntaxError("SVG rasterization did not produce PNG output.")
            image = Image.open(io.BytesIO(png_bytes))
            image.format = "SVG"
            return image
        except SyntaxError:
            raise
        except Exception as exc:
            raise SyntaxError(f"Unsupported SVG input: {exc}") from exc

    try:
        Image.register_open("SVG", _open, _accept)
        Image.register_extension("SVG", ".svg")
    except Exception:
        pass


def _rasterize_svg_to_png(image_path: str, dest_png: str) -> str:
    if _probe_optional_module("resvg_py"):
        rasterized = _rasterize_svg_with_resvg_py(image_path, dest_png)
        if rasterized:
            return rasterized
    if _probe_optional_module("cairosvg"):
        try:
            import cairosvg

            cairosvg.svg2png(url=image_path, write_to=dest_png)
            if os.path.isfile(dest_png) and os.path.getsize(dest_png) > 0:
                return dest_png
        except Exception:
            pass
    resvg_bin = _find_resvg()
    if resvg_bin:
        try:
            from .binaries import run_subprocess_binary

            try:
                os.remove(dest_png)
            except OSError:
                pass
            code, _stdout, _stderr = run_subprocess_binary(
                [resvg_bin, image_path, dest_png],
                timeout=120,
            )
            if code == 0 and os.path.isfile(dest_png) and os.path.getsize(dest_png) > 0:
                return dest_png
        except Exception:
            pass
    if _run_ffmpeg_frame_decode(image_path, dest_png):
        return dest_png
    raise _unavailable_error(
        "SVG decoding",
        "SVG input requires the optional 'resvg-py' or 'cairosvg' package, the 'resvg' CLI, "
        "or an FFmpeg build with SVG support. Install resvg-py (pip install resvg-py) to convert SVG files.",
    )


def _encode_avif_with_ffmpeg(
    frame: Image.Image,
    output_path: str,
    extension: str,
    quality_value: int,
    lossless: bool,
    encoder: str,
) -> None:
    from .binaries import get_ffmpeg_binary, run_subprocess_binary

    try:
        ffmpeg_bin = get_ffmpeg_binary()
    except Exception as exc:
        raise ValueError(f"FFmpeg could not be resolved for AVIF encoding: {exc}") from exc
    output_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(output_dir, exist_ok=True)
    crf = max(0, min(63, int(round((100 - quality_value) * 63 / 100))))
    with tempfile.TemporaryDirectory(prefix="janeconverter-avif-") as temp_dir:
        source_png = os.path.join(temp_dir, "frame.png")
        frame.save(source_png, format="PNG")
        temp_output = ""
        try:
            fd, temp_output = tempfile.mkstemp(
                prefix=".janeconverter-",
                suffix=extension or ".avif",
                dir=output_dir,
            )
            os.close(fd)
            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                source_png,
                "-frames:v",
                "1",
                "-c:v",
                encoder,
            ]
            if lossless:
                if encoder == "libsvtav1":
                    cmd.extend(["-crf", "0"])
                else:
                    cmd.extend(["-lossless", "1"])
            else:
                cmd.extend(["-crf", str(crf)])
                if encoder == "libaom-av1":
                    cmd.extend(["-b:v", "0"])
            cmd.extend(["-f", "avif", temp_output])
            try:
                code, _stdout, stderr = run_subprocess_binary(cmd, timeout=180)
            except OSError as exc:
                raise ValueError(f"FFmpeg could not be executed for AVIF encoding: {exc}") from exc
            if code != 0 or not os.path.isfile(temp_output) or os.path.getsize(temp_output) == 0:
                detail = stderr.strip() if isinstance(stderr, str) and stderr.strip() else ""
                raise ValueError(
                    "FFmpeg failed to encode AVIF output" + (f": {detail}" if detail else ".")
                )
            os.replace(temp_output, output_path)
            temp_output = ""
        finally:
            if temp_output and os.path.exists(temp_output):
                try:
                    os.remove(temp_output)
                except OSError:
                    pass


def _save_frames(
    frames: list[Image.Image],
    pillow_format: str,
    extension: str,
    output_path: str,
    save_options: dict,
    durations: list[int],
    source_info: dict,
) -> None:
    options = dict(save_options)
    if pillow_format == "PDF":
        options["save_all"] = True
        if len(frames) > 1:
            options["append_images"] = frames[1:]
    elif len(frames) > 1:
        options["save_all"] = True
        options["append_images"] = frames[1:]
        if durations:
            options["duration"] = durations
        if pillow_format in {"GIF", "PNG", "WEBP"}:
            options["loop"] = int(source_info.get("loop", 0) or 0)
        if pillow_format == "GIF":
            options["disposal"] = 2
    output_dir = os.path.dirname(os.path.abspath(output_path))
    temp_path = ""
    try:
        fd, temp_path = tempfile.mkstemp(
            prefix=".janeconverter-",
            suffix=extension,
            dir=output_dir,
        )
        os.close(fd)
        frames[0].save(temp_path, format=pillow_format, **options)
        os.replace(temp_path, output_path)
        temp_path = ""
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def convert_image_format(
    image_path: str,
    target_format: str | None,
    quality: str | int = "best",
    *,
    output_path: str | None = None,
    remove_source: bool = True,
    lossless: bool = False,
    resize: str | None = None,
    strip_metadata: bool = False,
    max_image_mp: float = 100.0,
    max_frames: int = MAX_ANIMATION_FRAMES,
) -> str:
    """Write an image in the selected format, optionally replacing its source.

    Captured social images retain the historical in-place behavior by default.
    Local conversion passes an explicit output path and keeps the input intact.
    Animated GIF, PNG, TIFF, and WebP inputs keep their frames when the target
    format can represent them. Camera RAW and SVG inputs are decoded through
    optional backends when available.
    """
    from PIL import Image, ImageOps

    _ensure_optional_pillow_plugins()
    normalized_format = str(target_format or "source").lower().strip().lstrip(".")
    if normalized_format in ("source", "original", ""):
        return image_path
    if normalized_format not in _FORMATS:
        raise ValueError(f"Unsupported image format: {target_format}")

    pillow_format, extension = _FORMATS[normalized_format]
    resize_spec = _parse_resize(resize)
    quality_value, numeric_quality = _resolve_quality(quality)
    max_pixels = int(max_image_mp * 1_000_000)
    if max_pixels < 1:
        raise ValueError("max_image_mp must be greater than zero.")
    frame_limit = max(1, int(max_frames))

    source_extension = os.path.splitext(image_path)[1].lower()
    decoded_temp = None
    open_path = image_path
    frames: list[Image.Image] = []
    try:
        if source_extension in _RAW_EXTENSIONS:
            decoded_temp = tempfile.TemporaryDirectory(prefix="janeconverter-raw-")
            open_path = _decode_raw_to_png(
                image_path,
                os.path.join(decoded_temp.name, "decoded.png"),
            )
        elif source_extension == ".svg":
            decoded_temp = tempfile.TemporaryDirectory(prefix="janeconverter-svg-")
            open_path = _rasterize_svg_to_png(
                image_path,
                os.path.join(decoded_temp.name, "decoded.png"),
            )

        durations: list[int] = []
        source_info: dict = {}
        source_mode = None
        source_format = None
        with Image.open(open_path) as source:
            if source.width < 1 or source.height < 1 or source.width * source.height > max_pixels:
                raise ValueError(
                    f"Image dimensions are invalid or exceed the {max_image_mp:g} MP safety limit."
                )
            source_format = source.format
            frame_count = getattr(source, "n_frames", 1)
            transform_requested = bool(
                resize_spec is not None
                or strip_metadata
                or lossless
                or numeric_quality
                or (frame_count > frame_limit)
            )
            if (
                source_format == pillow_format
                and source_extension == extension
                and not transform_requested
            ):
                if output_path is None:
                    return image_path
                output_dir = os.path.dirname(os.path.abspath(output_path))
                os.makedirs(output_dir, exist_ok=True)
                if os.path.abspath(output_path) == os.path.abspath(image_path):
                    return image_path
                shutil.copy2(image_path, output_path)
                if remove_source:
                    os.remove(image_path)
                return output_path

            source_info = dict(source.info)
            source_mode = source.mode
            pdf_target = pillow_format == "PDF"
            preserve_frames = frame_count > 1 and (
                source_format in _ANIMATED_FORMATS
                and (pillow_format in _ANIMATED_FORMATS or pdf_target)
            )
            frame_total = min(frame_count, frame_limit) if preserve_frames else 1
            source_orientation = None
            try:
                source_orientation = source.getexif().get(274)
            except Exception:
                pass
            needs_transpose = source_orientation in (2, 3, 4, 5, 6, 7, 8)
            for index in range(frame_total):
                source.seek(index)
                raw_frame = source.copy()
                frame = raw_frame
                if needs_transpose:
                    try:
                        transposed = ImageOps.exif_transpose(raw_frame)
                        if transposed is not raw_frame:
                            raw_frame.close()
                        frame = transposed
                    except Exception:
                        frame = raw_frame
                try:
                    if resize_spec is not None:
                        resized = _apply_resize(frame, resize_spec)
                        if resized is not frame:
                            frame.close()
                        frame = resized
                    if pillow_format == "JPEG" and frame.mode == "CMYK":
                        rgb_frame = frame.convert("RGB")
                        frame.close()
                        frame = rgb_frame
                    prepared = _prepare_frame(frame, pillow_format, extension)
                    frames.append(prepared)
                    if prepared is not frame:
                        frame.close()
                    duration = (
                        frame.info.get("duration", source_info.get("duration", 100))
                        if prepared is frame
                        else source_info.get("duration", 100)
                    )
                    durations.append(duration if duration is not None else 100)
                except Exception:
                    if frame is not None and not any(f is frame for f in frames):
                        try:
                            frame.close()
                        except Exception:
                            pass
                    raise

        if source_info.get("icc_profile") and source_mode == "CMYK" and any(
            frame.mode != "CMYK" for frame in frames
        ):
            raise ValueError(
                "A color-managed CMYK image needs a compatible output format to preserve its color profile."
            )

        if output_path is None:
            output_path = os.path.splitext(image_path)[0] + extension
        output_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(output_dir, exist_ok=True)

        if strip_metadata:
            for frame in frames:
                _strip_frame_metadata(frame)

        save_options: dict = {}
        icc_profile = source_info.get("icc_profile")
        if icc_profile and pillow_format in _ICC_SAVE_FORMATS:
            save_options["icc_profile"] = icc_profile

        if pillow_format == "AVIF":
            if _can_save_with_pillow("AVIF"):
                save_options["quality"] = 100 if lossless else quality_value
                if lossless:
                    save_options["lossless"] = True
                _save_frames(
                    frames,
                    pillow_format,
                    extension,
                    output_path,
                    save_options,
                    durations,
                    source_info,
                )
            else:
                encoder = _resolve_ffmpeg_avif_encoder()
                if not encoder:
                    raise _unavailable_error(
                        "AVIF encoding",
                        "AVIF output requires Pillow AVIF support (Pillow 11.3+ with AVIF or "
                        "pillow-avif-plugin) or FFmpeg with libaom-av1/libsvtav1. "
                        "Install one of them to enable AVIF output.",
                    )
                _encode_avif_with_ffmpeg(
                    frames[0],
                    output_path,
                    extension,
                    quality_value,
                    lossless,
                    encoder,
                )
        elif pillow_format == "HEIF":
            if not _can_save_with_pillow("HEIF"):
                raise _unavailable_error(
                    "HEIC/HEIF encoding",
                    "HEIC/HEIF output requires the optional 'pillow-heif' package. "
                    "Install it with: pip install pillow-heif",
                )
            save_options["quality"] = quality_value
            _save_frames(
                frames,
                pillow_format,
                extension,
                output_path,
                save_options,
                durations,
                source_info,
            )
        elif pillow_format == "JXL":
            if not _can_save_with_pillow("JXL"):
                raise _unavailable_error(
                    "JXL encoding",
                    "JXL output requires the optional 'pillow-jxl-plugin' package. "
                    "Install it with: pip install pillow-jxl-plugin",
                )
            save_options["quality"] = quality_value
            if lossless:
                save_options["lossless"] = True
            _save_frames(
                frames,
                pillow_format,
                extension,
                output_path,
                save_options,
                durations,
                source_info,
            )
        else:
            if pillow_format == "JPEG":
                save_options.update(quality=quality_value, optimize=True, progressive=True)
            elif pillow_format == "PNG":
                # PNG is mathematically lossless at every level; compress_level=1 yields
                # ~3x faster batch encoding without changing decoded pixel data.
                save_options["compress_level"] = 1
            elif pillow_format == "WEBP":
                save_options.update(quality=quality_value, method=6)
                if lossless:
                    save_options["lossless"] = True
            elif pillow_format == "PDF":
                save_options["quality"] = quality_value
            elif pillow_format == "GIF" and "transparency" in frames[0].info:
                save_options["transparency"] = frames[0].info["transparency"]
            _save_frames(
                frames,
                pillow_format,
                extension,
                output_path,
                save_options,
                durations,
                source_info,
            )
    finally:
        seen_ids = set()
        for f in frames:
            fid = id(f)
            if fid in seen_ids:
                continue
            seen_ids.add(fid)
            try:
                f.close()
            except Exception:
                pass
        if decoded_temp is not None:
            try:
                decoded_temp.cleanup()
            except Exception:
                pass

    if remove_source and os.path.abspath(output_path) != os.path.abspath(image_path):
        os.remove(image_path)
    return output_path


def images_to_pdf(
    image_paths: list[str],
    output_path: str,
    max_image_mp: float = 100.0,
) -> str:
    """Combine multiple images into a single multi-page PDF using Pillow."""
    from PIL import Image, ImageOps

    if not image_paths:
        raise ValueError("At least one image is required to build a PDF.")
    max_pixels = int(max_image_mp * 1_000_000)
    if max_pixels < 1:
        raise ValueError("max_image_mp must be greater than zero.")
    pages: list[Image.Image] = []
    try:
        for path in image_paths:
            with Image.open(path) as source:
                if source.width < 1 or source.height < 1 or source.width * source.height > max_pixels:
                    raise ValueError(
                        f"Image dimensions are invalid or exceed the {max_image_mp:g} MP safety limit."
                    )
                source_orientation = None
                try:
                    source_orientation = source.getexif().get(274)
                except Exception:
                    pass
                frame = source.copy()
                if source_orientation in (2, 3, 4, 5, 6, 7, 8):
                    try:
                        transposed = ImageOps.exif_transpose(frame)
                        if transposed is not frame:
                            frame.close()
                        frame = transposed
                    except Exception:
                        pass
                try:
                    prepared = _prepare_frame(frame, "PDF", ".pdf")
                except Exception:
                    frame.close()
                    raise
                pages.append(prepared)
                if prepared is not frame:
                    frame.close()
        output_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(output_dir, exist_ok=True)
        save_options: dict = {"save_all": True}
        if len(pages) > 1:
            save_options["append_images"] = pages[1:]
        pages[0].save(output_path, format="PDF", **save_options)
    finally:
        for page in pages:
            try:
                page.close()
            except Exception:
                pass
    return output_path


_register_svg_pillow_opener()
