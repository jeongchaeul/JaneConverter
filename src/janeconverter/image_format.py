"""Convert captured and local still images to common raster formats."""

from __future__ import annotations

import os
import shutil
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
}
_IMAGE_QUALITY = {"best": 95, "high": 90, "balanced": 80, "small": 65}
_ANIMATED_FORMATS = {"GIF", "PNG", "TIFF", "WEBP"}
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


def convert_image_format(
    image_path: str,
    target_format: str | None,
    quality: str = "best",
    *,
    output_path: str | None = None,
    remove_source: bool = True,
) -> str:
    """Write an image in the selected format, optionally replacing its source.

    Captured social images retain the historical in-place behavior by default.
    Local conversion passes an explicit output path and keeps the input intact.
    Animated GIF, PNG, TIFF, and WebP inputs keep their frames when the target
    format can represent them.
    """
    from PIL import Image, ImageOps

    normalized_format = str(target_format or "source").lower().strip().lstrip(".")
    if normalized_format in ("source", "original", ""):
        return image_path
    if normalized_format not in _FORMATS:
        raise ValueError(f"Unsupported image format: {target_format}")

    pillow_format, extension = _FORMATS[normalized_format]
    source_extension = os.path.splitext(image_path)[1].lower()
    with Image.open(image_path) as source:
        if source.width < 1 or source.height < 1 or source.width * source.height > 100_000_000:
            raise ValueError("Image dimensions are invalid or exceed the 100 MP safety limit.")
        source_format = source.format
        if (
            source_format == pillow_format
            and source_extension == extension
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
        frame_count = getattr(source, "n_frames", 1)
        preserve_frames = frame_count > 1 and source_format in _ANIMATED_FORMATS and pillow_format in _ANIMATED_FORMATS
        frame_total = min(frame_count, MAX_ANIMATION_FRAMES) if preserve_frames else 1
        frames = []
        durations = []
        try:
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
                    if pillow_format == "JPEG" and frame.mode == "CMYK":
                        rgb_frame = frame.convert("RGB")
                        frame.close()
                        frame = rgb_frame
                    prepared = _prepare_frame(frame, pillow_format, extension)
                    frames.append(prepared)
                    if prepared is not frame:
                        frame.close()
                    duration = frame.info.get("duration", source_info.get("duration", 100)) if prepared is frame else source_info.get("duration", 100)
                    durations.append(duration if duration is not None else 100)
                except Exception:
                    if frame is not None and not any(f is frame for f in frames):
                        try:
                            frame.close()
                        except Exception:
                            pass
                    raise

            if source_info.get("icc_profile") and source_mode == "CMYK" and any(frame.mode != "CMYK" for frame in frames):
                raise ValueError("A color-managed CMYK image needs a compatible output format to preserve its color profile.")

            if output_path is None:
                output_path = os.path.splitext(image_path)[0] + extension
            output_dir = os.path.dirname(os.path.abspath(output_path))
            os.makedirs(output_dir, exist_ok=True)

            quality_value = _IMAGE_QUALITY.get(str(quality).lower().strip(), 95)
            save_options = {}
            icc_profile = source_info.get("icc_profile")
            if icc_profile and pillow_format in {"JPEG", "PNG", "TIFF", "WEBP"}:
                save_options["icc_profile"] = icc_profile

            if pillow_format == "JPEG":
                save_options.update(quality=quality_value, optimize=True, progressive=True)
            elif pillow_format == "PNG":
                # PNG is mathematically lossless at every level; compress_level=1 yields
                # ~3x faster batch encoding without changing decoded pixel data.
                save_options["compress_level"] = 1
            elif pillow_format == "WEBP":
                save_options.update(quality=quality_value, method=6)
            elif pillow_format == "GIF" and "transparency" in frames[0].info:
                save_options["transparency"] = frames[0].info["transparency"]

            if len(frames) > 1:
                save_options["save_all"] = True
                save_options["append_images"] = frames[1:]
                if durations:
                    save_options["duration"] = durations
                if pillow_format in {"GIF", "PNG", "WEBP"}:
                    save_options["loop"] = int(source_info.get("loop", 0) or 0)
                if pillow_format == "GIF":
                    save_options["disposal"] = 2

            frames[0].save(output_path, format=pillow_format, **save_options)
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

    if remove_source and os.path.abspath(output_path) != os.path.abspath(image_path):
        os.remove(image_path)
    return output_path
